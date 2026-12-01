#!/usr/bin/env python3
"""Check Banking's scan output and slot-read limits on both Lua runtimes."""

import unittest

from sim.bench_bank_slot_counts import RUNTIMES, banking_source, make_scan, snapshot


def stack(item_id, count, **fields):
    return {"itemID": item_id, "stackCount": count, **fields}


def array(*rows):
    return dict(enumerate(rows, 1))


def row(path, pend, n, keep=2, cap=3):
    return {"path": path, "name": path.rsplit("/", 1)[-1], "to": "Alt",
            "keep": keep, "maxQ": cap, "pend": pend, "n": n}


def step(item_id, qty, source=None, dest=None):
    fields = {"itemID": item_id, "qty": qty, "name": f"Item {item_id}"}
    if source:
        return dict(fields, kind="move", **{"from": source, "to": dest})
    return dict(fields, kind="mail", to="Alt")


def plan(mode, *steps):
    return {"plan": {"mode": mode, "itemCount": len(steps), "steps": array(*steps)},
            "shown": True}


def check_scans(runtime, source, check_reads=True):
    prepare, run = make_scan(runtime, source)

    def check(scan, expected, reads, path=None):
        result, bags, bank = run(scan, path)
        result = snapshot(runtime, result)
        assert result == expected, (scan, path, result, expected)
        if check_reads:
            assert (bags, bank) == reads, (scan, path, (bags, bank), reads)

    slots = {
        0: [stack(10, 3), False, stack(12, 6, isLocked=True), {"itemID": 14},
            {"stackCount": 50}, stack(19, 11), stack(20, 11), stack(21, 5)],
        1: [stack(10, 4), stack(11, 4), stack(15, 1)],
        2: [stack(10, 3), stack(13, 8), False],
        3: [stack(13, 3), {"itemID": 16}],
        -3: [stack(17, 4), stack(13, 1)],
        -1: [stack(18, 99)],
    }
    groups = [
        {"path": "DefaultOnly", "items": [21],
         "opNames": {"warehousing": "Default", "mailing": "Default"}},
        {"path": "Parent", "items": [], "ops": {
            "warehousing": {"keepQty": "9"},
            "mailing": {"sendTo": "Alt", "keepQty": "2", "maxQty": "3"},
        }},
        {"path": "Parent/Child", "items": [10, 12, 13, 14, 16, 17, 18, "19", 20],
         "resolved": {
             "warehousing": {"keepQty": "9"},
             "mailing": {"sendTo": "Alt", "keepQty": "2", "maxQty": "3"},
         }},
        {"path": "Pusher", "items": [11, 15],
         "opNames": {"warehousing": "Push"}, "ops": {"mailing": {"sendTo": ""}},
         "resolved": {"warehousing": {"moveTo": "bank", "keepQty": 1},
                      "mailing": {"sendTo": ""}}},
    ]
    prepare({"slots": slots, "groups": groups})
    check("WarehousingScan", plan("warehousing", step(10, 2, "bank", "bags"),
                                  step(13, 9, "bank", "bags"), step(17, 4, "bank", "bags"),
                                  step(20, 2, "bags", "bank"), step(11, 3, "bags", "bank")),
          (11, 7))
    check("MailableGroups", {"rows": array(row("Parent", 0, 0), row("Parent/Child", 9, 3))},
          (11, 0))
    mail_plan = plan("mailing", step(10, 3), step(12, 3), step(20, 3))
    check("MailingScan", mail_plan, (11, 0))
    check("MailingScan", mail_plan, (11, 0), "Parent/Child")
    nothing_to_send = {"message": "mailing: nothing to send|r"}
    check("MailingScan", nothing_to_send, (0, 0), "Parent")
    check("MailingScan", nothing_to_send, (0, 0), "Pusher")
    check("MailingScan", nothing_to_send, (0, 0), "Unknown")

    prepare({"slots": slots, "groups": groups, "bankOpen": False, "mailOpen": False})
    check("WarehousingScan", {"message": "warehousing needs the bank frame open|r"}, (0, 0))
    check("MailingScan", {"message": "mailing needs the mailbox open|r"}, (0, 0))
    check("MailableGroups", {"rows": array(row("Parent", 0, 0), row("Parent/Child", 9, 3))},
          (11, 0))

    prepare({"slots": slots, "groups": [groups[0]]})
    check("WarehousingScan", {"message": "warehousing: nothing to move|r"}, (0, 0))
    check("MailableGroups", {"rows": {}}, (0, 0))
    check("MailingScan", nothing_to_send, (0, 0))

    prepare({"slots": {0: [stack(10, 1)]}, "groups": [
        {"path": "Parent/Child", "items": [10], "ops": {
            "warehousing": {}, "mailing": {"sendTo": "Alt"},
        }},
    ]})
    check("WarehousingScan", plan("warehousing", step(10, 1, "bags", "bank")), (1, 0))
    check("MailableGroups", {"rows": array(row("Parent/Child", 1, 1, keep=0, cap=0))}, (1, 0))
    check("MailingScan", plan("mailing", step(10, 1)), (1, 0))


class BankSlotCountsTests(unittest.TestCase):
    def test_scan_outputs_and_slot_reads(self):
        source = banking_source()
        for name, runtime in RUNTIMES:
            with self.subTest(runtime=name):
                check_scans(runtime, source)


if __name__ == "__main__":
    unittest.main()
