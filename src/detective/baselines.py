"""Methods without Claude, run after the reference and the current check (engine.start)."""

from .engine import Engine

CONTROL = "(control)"  # group names a component can never have
PUT_BACK = "(put back)"


def undo_one(engine: Engine) -> None:
    """Today's investigate() on the questions to explain: undo each suspect alone.
    No repair check. The control and each confirmed suspect are fixed, the others search."""
    groups = {CONTROL: []} | {s: [s] for s in engine.suspects}
    findings, ids = engine.compare(groups, CONTROL, engine.report.explain)
    causes = [f.component for f in findings if f.verdict == "confirmed"]
    engine.fixed(ids[CONTROL], *(ids[c] for c in causes))
    engine.finish(causes, repair_check=False)


def add_one_back(engine: Engine) -> None:
    """Screen every suspect alone, confirm each that broke questions, then a repair check."""
    causes, screens = [], {s: engine.screen([s]) for s in engine.suspects}
    for suspect, broken in screens.items():
        if broken:
            rest = [s for s in engine.suspects if s != suspect]
            groups = {PUT_BACK: rest, suspect: engine.suspects}
            findings, ids = engine.compare(groups, PUT_BACK, broken, len(engine.suspects))
            if findings[0].verdict == "confirmed":
                causes.append(suspect)
                engine.fixed(*ids.values())
    engine.finish(causes, repair_check=True)


STRATEGIES = {"undo_one": undo_one, "add_one_back": add_one_back}
