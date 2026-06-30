#!/usr/bin/env python
"""Self-healing agent for the books Scrapy project.

Reads the latest Spidermon heal report (``reports/heal-<spider>-<ts>.json``),
hands the diagnosis to Claude over the Anthropic API, and lets the model repair
the broken page-object selectors using a small, purpose-built tool surface:

* ``read_file``   — read a project file
* ``write_file``  — write a project file (confined to the repo)
* ``savefixture`` — re-save a fixture via ``scrapy savefixture`` (the ONLY way to
                    fetch page HTML — see scrapy-openspec/specs/fixture-testing)
                    and clean it
* ``run_pytest``  — run the test suite to verify a fix

After the agent finishes, the script runs ``pytest`` itself to confirm the repair
and prints the working-tree diff. It never commits.

Usage::

    python scripts/heal_agent.py                 # heal the latest report
    python scripts/heal_agent.py --report PATH    # heal a specific report
    python scripts/heal_agent.py --dry-run        # show what would be sent; no API call, no edits
    python scripts/heal_agent.py --max-iterations 30 --model claude-opus-4-8

Requires Anthropic credentials (``ANTHROPIC_API_KEY`` or an ``ant auth login``
profile) and, for ``savefixture``, ``ZYTE_API_KEY``.
"""

import argparse
import glob
import json
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-opus-4-8"
DEFAULT_REPORT_DIR = PROJECT_ROOT / "reports"
COMMAND_TIMEOUT = 600  # seconds

SYSTEM_PROMPT = """\
You are a self-healing agent for a Scrapy project that scrapes books.toscrape.com
using scrapy-poet page objects. A monitoring run flagged data-quality problems and
produced a heal report. Your job: repair the broken page-object selectors so that
coverage and schema validation pass again, then confirm with the test suite.

Hard rules (from the project's openspec — non-negotiable):
- The ONLY way to obtain fresh page HTML is the `savefixture` tool (it runs
  `scrapy savefixture`). NEVER ask for or assume HTML from any other source, and
  there is no web access available to you.
- Page object fields use the `@field` decorator (never `@property`). Classes
  subclass `WebPage` and `Returns[Item]` (never define `to_item()`). The `url`
  field returns `str(self.response.url)`.
- A fixture's `output.json` must match the selector output EXACTLY (no truncation).
  After fixing a selector, update that fixture's `output.json` to the correct
  expected values so the tests are consistent.
- Only switch a page object to `BrowserPage` if the data is genuinely absent from
  the fetched HTTP HTML. Prefer fixing the selector.
- Make the minimal change needed. Do not refactor unrelated code. Do not commit.

Workflow:
1. Read the heal report (provided below) and the affected page-object file.
2. For each affected page object, call `savefixture` to refresh its fixture, then
   `read_file` the produced `HttpResponse-body-clean.html` to inspect the markup.
3. Fix the broken `@field` selectors with `write_file`, and update the relevant
   fixture `output.json` to match.
4. Call `run_pytest` and iterate until all tests pass.
5. When the tests pass, stop and give a short summary: what was broken, what you
   changed, and the passing test result.
"""

TOOLS = [
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file inside the project. Returns the file contents.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Project-relative path, e.g. base/pages/books_toscrape_com.py",
                }
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Overwrite a UTF-8 text file inside the project with new contents.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project-relative path."},
                "content": {"type": "string", "description": "The full new file contents."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "savefixture",
        "description": (
            "Run `scrapy savefixture <page_object_class> <url>` to fetch fresh page "
            "HTML and save a test fixture, then clean it. Returns the command output "
            "and the path to the cleaned HTML for selector development. This is the "
            "only way to fetch page content."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "page_object_class": {
                    "type": "string",
                    "description": "Fully-qualified class, e.g. base.pages.books_toscrape_com.BooksToscrapeProductPage",
                },
                "url": {"type": "string", "description": "The URL to capture."},
            },
            "required": ["page_object_class", "url"],
        },
    },
    {
        "name": "run_pytest",
        "description": "Run the test suite (pytest). Returns the summary output.",
        "input_schema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Optional path to scope the run, e.g. a single fixture dir. Defaults to tests/.",
                }
            },
            "required": [],
        },
    },
]


def latest_report(report_dir: Path):
    reports = sorted(glob.glob(str(report_dir / "heal-*.json")))
    return Path(reports[-1]) if reports else None


def safe_path(rel: str) -> Path:
    """Resolve a project-relative path and confine it to the repo."""
    candidate = (PROJECT_ROOT / rel).resolve()
    if candidate != PROJECT_ROOT and PROJECT_ROOT not in candidate.parents:
        raise ValueError(f"path escapes project root: {rel}")
    return candidate


def run_command(args, timeout=COMMAND_TIMEOUT):
    proc = subprocess.run(
        args, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=timeout
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out


def clean_fixture(fixture_dir: Path) -> str:
    inputs = fixture_dir / "inputs"
    if not inputs.exists():
        return f"(no inputs dir at {fixture_dir})"
    code, out = run_command(
        [sys.executable, "scripts/clean_fixture.py", str(inputs)]
    )
    return out.strip()


def tool_read_file(inp):
    path = safe_path(inp_get(inp, "path"))
    if not path.exists():
        return f"ERROR: file does not exist: {path.relative_to(PROJECT_ROOT)}"
    text = path.read_text(encoding="utf-8", errors="replace")
    # Guard against dumping a huge raw fixture into context.
    if len(text) > 60_000:
        text = text[:60_000] + f"\n... [truncated, {len(text)} chars total]"
    return text


def tool_write_file(inp):
    path = safe_path(inp_get(inp, "path"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(inp_get(inp, "content"), encoding="utf-8")
    return f"wrote {path.relative_to(PROJECT_ROOT)} ({len(inp['content'])} chars)"


def tool_savefixture(inp):
    cls = inp_get(inp, "page_object_class")
    url = inp_get(inp, "url")
    code, out = run_command([sys.executable, "-m", "scrapy", "savefixture", cls, url])
    result = [f"savefixture exit={code}", out.strip()[-1500:]]
    m = re.search(r"written to (\S+?)\.?\s*$", out, re.MULTILINE)
    if m:
        rel = m.group(1)
        fixture_dir = (PROJECT_ROOT / rel)
        if not fixture_dir.exists():  # savefixture prints a path relative to fixtures/
            fixture_dir = PROJECT_ROOT / "tests" / "fixtures" / rel.split("fixtures/")[-1] \
                if "fixtures/" in rel else fixture_dir
        if fixture_dir.exists():
            result.append("clean: " + clean_fixture(fixture_dir))
            clean_html = fixture_dir / "inputs" / "HttpResponse-body-clean.html"
            if clean_html.exists():
                result.append(
                    "Clean HTML for selector development: "
                    + str(clean_html.relative_to(PROJECT_ROOT))
                )
    return "\n".join(result)


def tool_run_pytest(inp):
    target = inp.get("target") or "tests/"
    safe_path(target)  # validate
    code, out = run_command([sys.executable, "-m", "pytest", target, "-q"])
    tail = "\n".join(out.strip().splitlines()[-25:])
    return f"pytest exit={code}\n{tail}"


def inp_get(inp, key):
    val = inp.get(key)
    if val is None:
        raise ValueError(f"missing required tool input: {key}")
    return val


TOOL_HANDLERS = {
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "savefixture": tool_savefixture,
    "run_pytest": tool_run_pytest,
}


def execute_tool(name, inp):
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return f"ERROR: unknown tool {name}", True
    try:
        return handler(inp), False
    except Exception as exc:  # surface to the model so it can adapt
        return f"ERROR running {name}: {exc}", True


def build_initial_message(report: dict, report_path: Path) -> str:
    lines = [
        f"Heal report: {report_path.relative_to(PROJECT_ROOT)}",
        "```json",
        json.dumps(report, indent=2, sort_keys=True),
        "```",
        "",
        "Source of the affected page object file(s):",
    ]
    seen = set()
    for rem in report.get("remediation", []):
        rel = rem.get("page_object_file")
        if not rel or rel in seen:
            continue
        seen.add(rel)
        path = PROJECT_ROOT / rel
        lines.append(f"\n### {rel}")
        lines.append("```python")
        lines.append(path.read_text(encoding="utf-8") if path.exists() else "(missing)")
        lines.append("```")
    lines.append(
        "\nFix the selectors so the flagged fields pass coverage and validation, "
        "then run the tests. Use `savefixture` to get fresh HTML before editing selectors."
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", help="Path to a heal report JSON (default: latest in reports/).")
    parser.add_argument("--report-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-iterations", type=int, default=40)
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the prompt that would be sent and exit (no API call, no edits).")
    args = parser.parse_args(argv)

    report_path = Path(args.report) if args.report else latest_report(Path(args.report_dir))
    if not report_path or not report_path.exists():
        print(f"No heal report found in {args.report_dir}. Run a crawl first.")
        return 1
    report_path = report_path.resolve()

    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not report.get("needs_heal"):
        print(f"{report_path.name}: needs_heal=false — crawl is healthy, nothing to do.")
        return 0

    initial = build_initial_message(report, report_path)

    if args.dry_run:
        print("=== SYSTEM ===")
        print(SYSTEM_PROMPT)
        print("\n=== TOOLS ===")
        print(", ".join(t["name"] for t in TOOLS))
        print("\n=== INITIAL MESSAGE ===")
        print(initial)
        return 0

    import anthropic

    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": initial}]

    print(f"Healing from {report_path.name} with {args.model} ...")
    for i in range(args.max_iterations):
        response = client.messages.create(
            model=args.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            tools=TOOLS,
            messages=messages,
        )

        for block in response.content:
            if block.type == "text" and block.text.strip():
                print(f"\n[claude] {block.text.strip()}")

        if response.stop_reason == "refusal":
            print("Model refused the request; stopping.")
            return 2
        if response.stop_reason != "tool_use":
            break

        # Preserve full content (including thinking blocks) for the next turn.
        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            print(f"  → {block.name}({json.dumps(block.input)[:120]})")
            result, is_error = execute_tool(block.name, block.input)
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": result,
                "is_error": is_error,
            })
        messages.append({"role": "user", "content": tool_results})
    else:
        print(f"\nReached max iterations ({args.max_iterations}) without finishing.")

    # Independent verification — the script confirms the repair itself.
    print("\n=== Verifying with pytest ===")
    code, out = run_command([sys.executable, "-m", "pytest", "tests/", "-q"])
    print("\n".join(out.strip().splitlines()[-8:]))

    print("\n=== Working-tree diff (review before committing) ===")
    _, diff = run_command(["git", "diff", "--stat"])
    print(diff.strip() or "(no tracked changes — files may be untracked)")

    if code != 0:
        print("\npytest still failing — review the changes above.")
        return 1
    print("\nHeal complete. Tests pass. Review the diff and commit if satisfied.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
