"""Three-way sync planner: base (what this machine last synced), local (Orca's user folder)
and remote (the store). Pure: no I/O, so every rule here is unit-tested.

Rules, per preset key "<type>/<name>":
  * changed on one side only           -> copy it to the other side
  * changed on both sides, same result -> nothing to do
  * changed on both sides differently  -> CONFLICT: keep both. This machine's version keeps the
    name (here and in the store); the store's version is kept as
    "<name> (conflict <device> <stamp>)" on both sides.
  * deleted on one side, unchanged on the other -> delete on the other side
  * deleted on one side, edited on the other    -> the edit wins (nothing is dropped)

The base only moves for a key once both sides really hold the same content, so a step that
could not run (a local write deferred while Orca is open) is simply planned again next time.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .presets import Preset, conflict_copy


@dataclass
class Plan:
    store_writes: dict = field(default_factory=dict)  # key -> Preset
    store_deletes: set = field(default_factory=set)
    local_writes: dict = field(default_factory=dict)  # key -> Preset
    local_deletes: set = field(default_factory=set)
    # New base digests to record once the store commit is pushed / once local writes are done.
    # A value of None means "forget this key".
    base_after_store: dict = field(default_factory=dict)
    base_after_local: dict = field(default_factory=dict)
    conflicts: list = field(default_factory=list)  # human-readable descriptions
    notes: list = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.store_writes or self.store_deletes or self.local_writes or self.local_deletes)


def plan(base: dict, local: dict, remote: dict, device: str, stamp: str) -> Plan:
    out = Plan()
    for key in sorted(set(base) | set(local) | set(remote)):
        b = base.get(key)
        lp, rp = local.get(key), remote.get(key)
        ld = lp.digest() if lp else None
        rd = rp.digest() if rp else None
        l_changed, r_changed = ld != b, rd != b

        if not l_changed and not r_changed:
            if ld is not None:
                out.base_after_store[key] = ld
            continue

        if ld == rd:  # both sides already agree (same edit, or deleted on both)
            out.base_after_store[key] = ld
            continue

        if l_changed and not r_changed:
            if lp is None:
                out.store_deletes.add(key)
                out.base_after_store[key] = None
            else:
                out.store_writes[key] = lp
                out.base_after_store[key] = ld
            continue

        if r_changed and not l_changed:
            if rp is None:
                out.local_deletes.add(key)
                out.base_after_local[key] = None
            else:
                out.local_writes[key] = rp
                out.base_after_local[key] = rd
            continue

        # Changed on both sides, differently.
        if lp is None:  # deleted here, edited there: keep the edit
            out.local_writes[key] = rp
            out.base_after_local[key] = rd
            out.notes.append(f"{key}: deleted here but edited elsewhere; restoring the edited version")
        elif rp is None:  # edited here, deleted there: keep the edit
            out.store_writes[key] = lp
            out.base_after_store[key] = ld
            out.notes.append(f"{key}: deleted elsewhere but edited here; keeping this version")
        else:
            copy = conflict_copy(rp, device, stamp)
            out.store_writes[key] = lp
            out.base_after_store[key] = ld
            out.store_writes[copy.key] = copy
            out.local_writes[copy.key] = copy
            out.base_after_local[copy.key] = copy.digest()
            out.conflicts.append(f"{key}: edited here and elsewhere; the other version is kept as '{copy.key}'")
    return out
