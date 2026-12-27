"""Review a pinned snapshot or capture a public PR, without publishing to the remote."""

import json
import os
import sys
import tempfile
from argparse import ArgumentParser, Namespace
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path


def _local_path(parser: ArgumentParser, option: str, value: str | None) -> Path:
    if not value or not value.strip() or "\x00" in value or value.startswith(("//", "\\\\")) or "://" in value:
        parser.error(f"{option} requires a local path")
    return Path(value)


def _write_json(path: Path, body: str) -> None:
    """Do not leave a partial plan or truncate the previous one on failure."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, prefix=".review-plan-", delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(body)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True, kw_only=True)
class ReviewPlanCommand:
    directory: Path | None
    model: str | None
    output: Path | None
    db: Path | None = None
    decisions: Path | None = None
    routing: str | None = None
    url: str | None = None
    full_replan: bool = False
    pro_review_of: Path | None = None
    focus_path: str | None = None

    @classmethod
    def from_cli(cls, parser: ArgumentParser, args: Namespace) -> "ReviewPlanCommand":
        if args.rest:
            parser.error("review_plan accepts no trailing arguments. Place all options before the command.")
        incompatible = ("issue_url", "diff_file", "output", "config_branch", "extra_config_url")
        if args.stdin or any(getattr(args, key, None) is not None for key in incompatible):
            parser.error("review_plan requires local snapshot options")
        if (args.pr_url is None) == (args.snapshot is None):
            parser.error("Choose exactly one of --pr_url and --snapshot")
        directory = None
        if args.pr_url is not None:
            from pr_agent.reviewpilot.github_fetch import parse_pr_url

            try:
                parse_pr_url(args.pr_url)
            except ValueError:
                parser.error("Invalid public GitHub pull request URL")
        else:
            directory = _local_path(parser, "--snapshot", args.snapshot)
            if not directory.is_dir():
                parser.error("--snapshot must name an existing directory")
        from pr_agent.reviewpilot.deepseek import DEFAULT_MODEL, validate_model

        model = None if args.rules_only else (DEFAULT_MODEL if args.model is None else args.model)
        if model == "deepseek-v4-pro":
            parser.error("Use --pro-review-of with --snapshot and --focus-path for a single Pro review")
        if model is not None:
            try:
                validate_model(model)
            except ValueError as exc:
                parser.error(f"--model: {exc}")
        output = None
        if args.json_output is not None:
            output = _local_path(parser, "--json-output", args.json_output)
            if output.name.lower().startswith(".env"):
                parser.error("--json-output cannot overwrite an environment file")
            if output.is_symlink() or (directory and output.resolve().is_relative_to(directory.resolve())):
                parser.error("--json-output cannot replace a snapshot file or a symbolic link")
        db, decisions = None, None
        if args.review_db is not None:
            db = _local_path(parser, "--review-db", args.review_db)
            if (db.is_symlink() or (directory and db.resolve().is_relative_to(directory.resolve()))
                    or db.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}
                    or db.name.lower().startswith(".env") or (db.exists() and not db.is_file())):
                parser.error("--review-db requires a local .db, .sqlite or .sqlite3 outside the snapshot")
        if args.decisions is not None:
            decisions = _local_path(parser, "--decisions", args.decisions)
            if not db or not decisions.is_file() or decisions.is_symlink() or decisions.suffix.lower() != ".json":
                parser.error("--decisions requires a local JSON file and --review-db")
            if ((directory and decisions.resolve().is_relative_to(directory.resolve()))
                    or decisions.stat().st_size > 2_000_000):
                parser.error("Use a separate decision file of at most 2 MB")
        if output and any(output.resolve() == source.resolve() for source in (db, decisions) if source):
            parser.error("The output cannot overwrite the database or decisions")
        prior = None
        if args.pro_review_of is not None or args.focus_path is not None:
            if (not directory or not args.pro_review_of or not args.focus_path or args.model or args.rules_only
                    or args.routing or args.full_replan or db or decisions):
                parser.error("Use --pro-review-of with --snapshot and --focus-path alone, plus optional --json-output")
            prior = _local_path(parser, "--pro-review-of", args.pro_review_of)
            if (prior.suffix.lower() != ".json" or prior.is_symlink() or not prior.is_file()
                    or prior.name.lower().startswith(".env") or prior.stat().st_size > 64_000_000
                    or (output and output.resolve() == prior.resolve())):
                parser.error("Use a distinct local review plan JSON of at most 64 MB")
        return cls(directory=directory, model=model, output=output, db=db, decisions=decisions, routing=args.routing,
                   url=args.pr_url, full_replan=args.full_replan, pro_review_of=prior, focus_path=args.focus_path)

    async def run(self) -> int:
        saved_revision = None
        try:
            with redirect_stdout(sys.stderr):
                from pr_agent.reviewpilot.pipeline import build_plan
                from pr_agent.reviewpilot.runtime import degraded_run

                options = {}
                if self.full_replan:
                    options["full_replan"] = True
                if self.db:
                    options["db"] = str(self.db)
                if self.decisions:
                    options["decisions"] = json.loads(self.decisions.read_text(encoding="utf-8-sig"))
                    if not isinstance(options["decisions"], dict):
                        raise ValueError("Expected a JSON decisions object")
                if self.routing:
                    options["route"] = self.routing
                directory = self.directory
                if self.url:
                    from pr_agent.reviewpilot.github_fetch import fetch_public_pr
                    from pr_agent.reviewpilot.pipeline import ROOT

                    capture = await fetch_public_pr(self.url, ROOT.parent / ".reviewpilot" / "live")
                    directory = capture.directory
                    print(f"Captured public PR in {directory}", file=sys.stderr)
                if self.pro_review_of:
                    from pr_agent.reviewpilot.pipeline import validate_plan
                    from pr_agent.reviewpilot.routing import manual_review
                    from pr_agent.reviewpilot.snapshot import _json, load_snapshot

                    prior = _json(self.pro_review_of.parent, self.pro_review_of.name)
                    validate_plan(prior)
                    snap = load_snapshot(directory)
                    opinion = await manual_review(snap, prior, self.focus_path)
                    plan = dict(kind="SecondOpinion", snapshot=snap.identity, run_id=prior["run_id"],
                                path=self.focus_path, **opinion)
                    mode = "manual_pro"
                    degraded = opinion["dispute"]["status"] == "unverified"
                else:
                    plan = await build_plan(str(directory), model=self.model, **options)
                    if not isinstance(plan, dict) or plan.get("kind") != "ReviewPlan":
                        raise ValueError("Pipeline did not return a ReviewPlan")
                    mode = plan.get("mode")
                    if mode not in ("replay", "rules_only") or (self.model is None and mode != "rules_only"):
                        raise ValueError("Unexpected ReviewPlan mode for a local snapshot")
                    saved_revision = plan.get("iteration", {}).get("revision")
                    degraded = degraded_run(plan, self.model is not None)
            body = json.dumps(plan, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            if self.output is None:
                sys.stdout.write(body)
                sys.stdout.flush()
            else:
                _write_json(self.output, body)
                print(f"review_plan ({mode}) written to {self.output}", file=sys.stderr)
            if degraded:
                print("review_plan degraded: incomplete coverage or model unavailable.", file=sys.stderr)
                return 3
            if plan.get("warnings"):
                print(f"review_plan ({mode}): check the warnings array for limitations.", file=sys.stderr)
            return 0
        except Exception as exc:
            if saved_revision is not None:
                print(f"Database revision {saved_revision} already saved. Output failed.", file=sys.stderr)
            print(f"review_plan failed ({type(exc).__name__}): {getattr(exc, 'code', 'analysis_or_export')}",
                  file=sys.stderr)
            if getattr(exc, "retry_after", None) is not None:
                print(f"Retry after {exc.retry_after} seconds.", file=sys.stderr)
            return 1
