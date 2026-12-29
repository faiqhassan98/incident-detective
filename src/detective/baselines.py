"""Methods without Claude, run after the reference and the current check (engine.start)."""

from .engine import Engine

CONTROL = "(control)"  # group names a component can never have
PUT_BACK = "(put back)"


def undo_one(engine: Engine) -> None:
    """Today's investigate() on the questions to explain: undo each suspect alone, then the
    repair check. The control and each confirmed suspect are fixed, the others search."""
    groups = {CONTROL: []} | {s: [s] for s in engine.suspects}
    findings, ids = engine.compare(groups, CONTROL, engine.report.explain)
    causes = [f.component for f in findings if f.verdict == "confirmed"]
    engine.fixed(ids[CONTROL], *(ids[c] for c in causes))
    engine.finish(causes)


def confirmed(engine: Engine, suspect: str, broken: set[str]) -> bool:
    """The suspect put back against a fresh reference, on the questions its screen broke."""
    rest = [s for s in engine.suspects if s != suspect]
    groups = {PUT_BACK: rest, suspect: engine.suspects}
    findings, ids = engine.compare(groups, PUT_BACK, broken, len(engine.suspects))
    if findings[0].verdict == "confirmed":
        engine.fixed(*ids.values())
    return findings[0].verdict == "confirmed"


def add_one_back(engine: Engine) -> None:
    """Screen every suspect alone, confirm each that broke questions, then a repair check."""
    screens = {s: engine.screen([s]) for s in engine.suspects}
    engine.finish([s for s, broken in screens.items() if broken and confirmed(engine, s, broken)])


def split_half(engine: Engine) -> None:
    """Put back each half of a group that breaks, starting from all suspects (the current
    check), in the order of /changes, then backend. Confirm each single suspect that breaks,
    then a repair check. A group that breaks while none of its halves does is reported as
    changes that may only fail together, never as a cause."""
    singles, groups = {}, [engine.suspects]
    while groups:
        group = groups.pop(0)
        if len(group) == 1:
            singles[group[0]] = engine.screen(group)  # already screened as a half
            continue
        halves = [group[: len(group) // 2], group[len(group) // 2 :]]
        breaking = [half for half in halves if engine.screen(half)]  # always both halves
        groups += breaking
        if not breaking and engine.screen(group):
            engine.report.together.append("+".join(group))
    engine.finish([s for s, broken in singles.items() if broken and confirmed(engine, s, broken)])


STRATEGIES = {"undo_one": undo_one, "add_one_back": add_one_back, "split_half": split_half}
