"""Append-only, workspace-wide render ownership over an atomic insert store.

An app owns all its coordinator/child allocations until the provider reports
that exact app stopped. There is no expiring lease, delete, or get-then-pop race.
The caller supplies a store with Modal Dict's get/put(skip_if_exists) semantics.
"""

import re
import uuid

from . import jobs
from .errors import BalagError
from .spatial_master_stage import seal

CONTRACT = "render-owner-v1"
RELEASE = "render-owner-release-v1"
DESCRIPTIONS = ("balag-processed-graph", "balag-master-export", "balag-spatial-field")
MAX_EPOCHS = 1024
CHECKPOINT = "render-owner-checkpoint-v1"
HEAD = "render-owner-head"  # Mutable, non-authoritative start hint only.


class DurableStore:
    """Atomic arbitration backed by immutable records that cannot expire.

    Modal Dict entries expire after inactivity. A missing entry is therefore
    restored from the durable journal before absent insertion is attempted.
    Sync existing entries too: a prior caller may have died after insertion but
    before journaling. No compute starts until the successful claim is durable.
    """

    def __init__(self, atomic, read, publish):
        self.atomic, self.read, self.publish = atomic, read, publish

    def get(self, key):
        current, durable = self.atomic.get(key), self.read(key)
        if current is None and durable is not None:
            self.atomic.put(key, durable, skip_if_exists=True)
            current = self.atomic.get(key)
        if current is not None:
            if durable is None:
                self.publish(key, current)
            elif durable != current:
                raise BalagError("Atomic render owner conflicts with its durable journal.")
        return current

    def put(self, key, value, *, skip_if_exists):
        if not skip_if_exists:
            raise BalagError("Render ownership requires atomic absent insertion.")
        won = self.atomic.put(key, value, skip_if_exists=True)
        if won:
            self.publish(key, value)
        return won

    def head(self):
        """Advisory start epoch; never trusted without its immutable checkpoint."""
        try:
            value = self.atomic.get(HEAD)
        except Exception:
            return None
        return value if type(value) is int and 0 < value < MAX_EPOCHS else None

    def set_head(self, epoch):
        self.atomic.put(HEAD, epoch)


def _owner(value, epoch):
    jobs._unseal(value, "id")
    if (
        set(value) != {"contract", "epoch", "token", "app_id", "description", "request_id", "id"}
        or value["contract"] != CONTRACT
        or type(value["epoch"]) is not int
        or value["epoch"] != epoch
        or not isinstance(value["token"], str)
        or re.fullmatch("[a-f0-9]{32}", value["token"]) is None
        or not isinstance(value["app_id"], str)
        or re.fullmatch("ap-[A-Za-z0-9]{22}", value["app_id"]) is None
        or value["description"] not in DESCRIPTIONS
        or not isinstance(value["request_id"], str)
        or re.fullmatch("[a-f0-9]{64}", value["request_id"]) is None
    ):
        raise BalagError("Invalid remote render owner; preserve its records.")
    return value


def _checkpoint(value, epoch, owner):
    """An immutable attestation, written only after a verified claim at ``epoch``,
    that every owner before ``epoch`` has an authoritative release witness."""
    jobs._unseal(value, "id")
    if (
        set(value) != {"contract", "epoch", "covered_from", "previous", "releases_digest", "owner_id", "id"}
        or value["contract"] != CHECKPOINT
        or type(value["epoch"]) is not int or value["epoch"] != epoch
        or type(value["covered_from"]) is not int or not 0 <= value["covered_from"] <= epoch
        or (value["covered_from"] == 0) != (value["previous"] is None)
        or value["owner_id"] != owner["id"]
        or not isinstance(value["releases_digest"], str)
        or re.fullmatch("[a-f0-9]{64}", value["releases_digest"]) is None
    ):
        raise BalagError("Invalid render ownership checkpoint; preserve its records.")
    return value


def _start(store):
    """Resume the scan at the newest verifiable checkpoint, else from zero.

    The head hint only chooses where to look. Safety comes from the immutable
    checkpoint bound to the actual owner record at that epoch; an absent hint,
    checkpoint or owner falls back to the complete scan.
    """
    head = getattr(store, "head", None)
    epoch = head() if head else None
    if epoch is None:
        return 0, None
    value, owner = store.get(f"render-checkpoint:{epoch:06d}"), store.get(f"render-owner:{epoch:06d}")
    if value is None or owner is None:
        return 0, None
    return epoch, _checkpoint(value, epoch, _owner(owner, epoch))


def _record_checkpoint(store, epoch, owner, covered_from, previous, releases):
    """Performance only: a failure here never affects the completed claim."""
    try:
        value = seal({"contract": CHECKPOINT, "epoch": epoch, "covered_from": covered_from,
                      "previous": previous, "releases_digest": jobs.digest(releases),
                      "owner_id": owner["id"]})
        if store.put(f"render-checkpoint:{epoch:06d}", value, skip_if_exists=True):
            set_head = getattr(store, "set_head", None)
            if set_head:
                set_head(epoch)
    except Exception:
        pass


def claim(store, *, app_id, description, request_id, observe):
    """Claim before any compute, or reconcile only an authoritatively stopped app.

    Atomic absent insertion arbitrates both claims and immutable stop witnesses.
    A contender never erases another caller's claim, even during handover.
    """
    candidate = seal(
        {"contract": CONTRACT, "epoch": 0, "token": uuid.uuid4().hex,
         "app_id": app_id, "description": description, "request_id": request_id}
    )
    _owner(candidate, 0)
    start, checkpoint = _start(store)
    releases = []
    for epoch in range(start, MAX_EPOCHS):
        key = f"render-owner:{epoch:06d}"
        current = store.get(key)
        if current is None:
            candidate = seal({**{k: v for k, v in candidate.items() if k != "id"}, "epoch": epoch})
            if store.put(key, candidate, skip_if_exists=True):
                if epoch > start:
                    _record_checkpoint(store, epoch, candidate, start,
                                       checkpoint["id"] if checkpoint else None, releases)
                return candidate
            current = store.get(key)
        if current is None:
            raise BalagError("Remote ownership insertion has uncertain visibility; do not dispatch.")
        current = _owner(current, epoch)
        released_key = "render-release:" + current["token"]
        released = store.get(released_key)
        if released is None:
            observation = observe(current["app_id"], description=current["description"])
            if observation.get("app_id") != current["app_id"] or observation.get("state") != "stopped":
                raise BalagError(
                    "Render owner " + current["app_id"] + " is live or unknown; follow it before dispatch."
                )
            released = seal({"contract": RELEASE, "owner_id": current["id"],
                             "observation": observation})
            store.put(released_key, released, skip_if_exists=True)
            released = store.get(released_key)
        jobs._unseal(released, "id")
        if (
            set(released) != {"contract", "owner_id", "observation", "id"}
            or released["contract"] != RELEASE
            or released["owner_id"] != current["id"]
            or released["observation"].get("app_id") != current["app_id"]
            or released["observation"].get("state") != "stopped"
        ):
            raise BalagError("Foreign render stop witness; do not dispatch.")
        releases.append([epoch, current["id"], released["id"]])
    raise BalagError("Render ownership history reached1024claims; explicit archive/migration required.")
