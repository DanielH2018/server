"""The pin gate's and the hold clear's fakes for `build_tools`: no landing test reads DEPLOY_HOLD,
the registry or the cluster, or runs a gate set.

`Fakes.pins`, `Fakes.deploy_hold`, `Fakes.last_good` and `Fakes.gates` are what each read
answers, and each call lands in the shared `calls` list. A list is read one entry per call, the
last entry repeating.
"""

from deploy_tools.land_lib.hold_reads import HoldReads, applied
from deploy_tools.land_lib.pin_reads import PinReads
from lib.cluster_pin import Pin

# Where every faked pin lives; the gate reads only the value.
PIN_FILE = "k8s/roles/system-upgrade/defaults/main.yml"


def pin_fakes(f, calls: list) -> PinReads:
    """The reads that stand in for `pin_reads`."""

    def pins_at(checkout, sha):
        calls.append(("pins_at", (sha,), {}))
        return {key: Pin(PIN_FILE, value) for key, value in f.pins.get(sha, {}).items()}

    def answer(name, values):
        seq = values if isinstance(values, list) else [values]

        def read(*args):
            calls.append((name, args, {}))
            value = seq[min(sum(c[0] == name for c in calls), len(seq)) - 1]
            if isinstance(value, Exception):
                raise value
            return value

        return read

    return PinReads(
        pins_at=pins_at,
        hold=answer("hold", f.deploy_hold),
        last_good=answer("last_good", f.last_good),
        run_gates=answer("run_gates", f.gates),
    )


def hold_fakes(f, calls: list) -> HoldReads:
    """The reads that stand in for `hold_reads`: `f.published` by tag, and `f.kustomizations`."""

    def digest(tag):
        calls.append(("digest", (tag,), {}))
        answer = f.published.get(tag)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def kustomizations():
        if isinstance(f.kustomizations, Exception):
            raise f.kustomizations
        return applied(f.kustomizations)

    return HoldReads(digest=digest, kustomizations=kustomizations)
