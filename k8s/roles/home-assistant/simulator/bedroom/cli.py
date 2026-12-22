"""The simulator's commands. `bedroom_sim.py` runs this inside Home Assistant's environment."""

import argparse
import io
import json
import multiprocessing
import subprocess
import tarfile
import tempfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import nullcontext
from pathlib import Path

from bedroom.day import FAULTS, VOCABULARY, Day, random_day
from bedroom.known import KNOWN
from bedroom.play import play
from bedroom.promises.book import RULES, SOURCES
from bedroom.rules import Breach, judge
from bedroom.shrink import shrink

ROLE = Path(__file__).resolve().parent.parent.parent
SHIPPED = "k8s/roles/home-assistant/files"


class _Checkout:
    """The role's files at a git ref, in a directory of their own."""

    def __init__(self, ref: str):
        self.ref = ref

    def __enter__(self) -> Path:
        self._dir = tempfile.TemporaryDirectory(prefix="bedroom-sim-ref-")
        archive = subprocess.run(
            ["git", "archive", self.ref, SHIPPED],
            cwd=ROLE.parents[2],
            check=True,
            capture_output=True,
        )
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(self._dir.name, filter="data")
        return Path(self._dir.name) / SHIPPED

    def __exit__(self, *_: object) -> None:
        self._dir.cleanup()


def _files(ref: str | None) -> _Checkout | nullcontext[Path]:
    return _Checkout(ref) if ref else nullcontext(ROLE / "files")


def _day(text: str) -> Day:
    """A day from a file, or the random day of a seed."""
    return random_day(int(text)) if text.isdigit() else Day.load(Path(text))


def _breaches(
    day: Day, files: Path, lighting: Path, only: str | None = None
) -> list[Breach]:
    return judge(play(day, files, lighting), only)


def _print(day: Day, found: list[Breach]) -> None:
    from datetime import datetime

    from bedroom.day import ZONE

    print(f"{len(found)} broken promise(s), {len(day.events)} events from {day.start}")
    for breach in found:
        at = datetime.fromtimestamp(breach.at, ZONE)
        print(f"  {at:%a %H:%M:%S}  {breach.rule}: {breach.what}")


def cmd_play(args: argparse.Namespace) -> int:
    """Play one day and list its broken promises."""
    day = _day(args.day)
    with _files(args.ref) as files:
        trace = play(day, files, args.lighting)
    if args.journal:
        args.journal.write_text(
            "\n".join(json.dumps(row) for row in trace.journal) + "\n"
        )
    if args.events:
        print("\n".join(day.lines()))
    found = judge(trace, args.rule)
    _print(day, found)
    return 1 if found else 0


def cmd_shrink(args: argparse.Namespace) -> int:
    """Cut a day down to the fewest events that still break one rule."""
    with _files(args.ref) as files:
        short = shrink_to(args.rule, _day(args.day), files, args.lighting)
        found = _breaches(short, files, args.lighting, args.rule)
    print("\n".join(short.lines()))
    _print(short, found[:1])
    print(short.to_json())
    return 0


def shrink_to(rule: str, day: Day, files: Path, lighting: Path) -> Day:
    """The shortest day found that still breaks `rule`."""

    def breaks(candidate: Day) -> float | None:
        found = _breaches(candidate, files, lighting, rule)
        begins = candidate.begins().timestamp()
        return (found[0].at - begins) / 60 if found else None

    return shrink(day, breaks)


def _hunt_one(
    seed: int, faults: float, files: Path, lighting: Path
) -> tuple[int, list[Breach]]:
    return seed, _breaches(random_day(seed, faults), files, lighting)


def _shrink_one(
    rule: str, seed: int, faults: float, files: Path, lighting: Path
) -> tuple[str, int, Day]:
    return rule, seed, shrink_to(rule, random_day(seed, faults), files, lighting)


def cmd_hunt(args: argparse.Namespace) -> int:
    """Play random days, and list every broken promise with a few shortened examples."""
    args.out.mkdir(parents=True, exist_ok=True)
    rows = args.out / "broken.jsonl"
    seeds: dict[str, set[int]] = defaultdict(set)
    spawn = multiprocessing.get_context("spawn")
    with (
        _files(args.ref) as files,
        rows.open("a") as out,
        ProcessPoolExecutor(
            args.jobs, mp_context=spawn, max_tasks_per_child=25
        ) as pool,
    ):
        where = (args.faults, files, args.lighting)
        days = range(args.seed, args.seed + args.days)
        for job in as_completed(pool.submit(_hunt_one, s, *where) for s in days):
            seed, found = job.result()
            for breach in found:
                row = {"seed": seed, "faults": args.faults, "rule": breach.rule}
                row |= {"at": breach.at, "what": breach.what}
                out.write(json.dumps(row) + "\n")
                seeds[breach.rule].add(seed)
            out.flush()
        print(f"{args.days} days, {len(seeds)} of {len(RULES)} promises broken; {rows}")
        for name, broken in sorted(seeds.items(), key=lambda kv: -len(kv[1])):
            print(f"  {name}: {len(broken)} days, such as {sorted(broken)[:8]}")
        shortened = [
            pool.submit(_shrink_one, name, seed, *where)
            for name, broken in seeds.items()
            for seed in sorted(broken)[: args.shrink]
        ]
        for job in as_completed(shortened):
            name, seed, short = job.result()
            (args.out / f"{name}-{seed}.json").write_text(short.to_json() + "\n")
            print(f"\n{name}, from seed {seed}", *short.lines(), sep="\n  ", flush=True)
    return 0


def cmd_known(args: argparse.Namespace) -> int:
    """Check that each known fault is still seen in the code that had it."""
    missed = 0
    for fault in KNOWN:
        with _Checkout(fault.ref) as files:
            found = bool(_breaches(fault.day, files, args.lighting, fault.rule))
        now = bool(_breaches(fault.day, ROLE / "files", args.lighting, fault.rule))
        missed += not found
        state = "found" if found else "MISSED"
        today = "still there" if now else "fixed here"
        print(
            f"{state}, {today}  #{fault.issue} {fault.what} ({fault.rule})", flush=True
        )
    print(f"{len(KNOWN) - missed} of {len(KNOWN)} known faults found")
    return 1 if missed else 0


def cmd_list(_: argparse.Namespace) -> int:
    """List the promises, the events and the faults."""
    for name, rule in RULES.items():
        print(
            f"{name}\n  {(rule.__doc__ or '').splitlines()[0]}\n  from: {SOURCES[name]}"
        )
    for title, table in (("events", VOCABULARY), ("faults", FAULTS)):
        print(f"\n{title}")
        for name, meaning in table.items():
            print(f"  {name}: {meaning}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="bedroom_sim.py", description=__doc__)
    parser.add_argument("--lighting", type=Path, required=True, help=argparse.SUPPRESS)
    commands = parser.add_subparsers(required=True)

    def command(run, name: str) -> argparse.ArgumentParser:
        made = commands.add_parser(name, help=run.__doc__, description=run.__doc__)
        made.set_defaults(run=run)
        return made

    for name, run in (("play", cmd_play), ("shrink", cmd_shrink)):
        made = command(run, name)
        made.add_argument("day", help="a day's JSON file, or the seed of a random day")
        made.add_argument("--rule", choices=RULES, required=name == "shrink")
        made.add_argument(
            "--ref", help="play the files of this git ref, not the working tree's"
        )
        if name == "play":
            made.add_argument(
                "--events", action="store_true", help="print the day first"
            )
            made.add_argument(
                "--journal", type=Path, help="write everything that happened here"
            )
    hunt = command(cmd_hunt, "hunt")
    hunt.add_argument("--days", type=int, default=20)
    hunt.add_argument("--seed", type=int, default=0, help="the first day's seed")
    hunt.add_argument("--jobs", type=int, default=2)
    hunt.add_argument(
        "--faults", type=float, default=1.0, help="how often devices fail; 0 is never"
    )
    hunt.add_argument(
        "--ref", help="play the files of this git ref, not the working tree's"
    )
    hunt.add_argument(
        "--shrink",
        type=int,
        default=2,
        help="how many days to shorten for each promise",
    )
    hunt.add_argument(
        "--out", type=Path, required=True, help="a directory for the rows and the days"
    )
    command(cmd_known, "known")
    command(cmd_list, "list")
    args = parser.parse_args()
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
