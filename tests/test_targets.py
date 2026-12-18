"""Tests for door target resolution, selection, and switch handling."""

from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout
from typing import Sequence

from my2n_door.errors import ApiError, My2nError
from my2n_door.models import AccessDevice, DeviceCredentials, DoorSwitch, DoorTarget, MobileDevice
from my2n_door.targets import (
    choose_switch,
    choose_target_for_open,
    format_switches,
    load_targets,
    print_targets,
    resolve_target,
)

CREDS = DeviceCredentials("7", "pw")
BUILDING_DOOR = AccessDevice(
    id="9001",
    name="Building Door",
    switches=(DoorSwitch(1, "Main", "00*"), DoorSwitch(2, "2")),
    features=("UNLOCK_OVER_API",),
    openable=True,
)
NO_API_DOOR = AccessDevice(id="9002", name="No API Door", switches=(), features=(), openable=False)


def make_target(access: AccessDevice = BUILDING_DOOR, mobile_id: str = "123") -> DoorTarget:
    """Create a DoorTarget fixture."""
    return DoorTarget(access=access, credentials=CREDS, mobile_id=mobile_id, mobile_name="Front")


class DummyApi:
    """API double for load_targets tests."""

    def __init__(self, mobiles: Sequence[MobileDevice], phonebooks: dict[str, Sequence[AccessDevice]]) -> None:
        self.mobiles = list(mobiles)
        self.phonebooks = phonebooks

    def list_mobile_devices(self, token: str) -> list[MobileDevice]:
        return self.mobiles

    def phonebook(self, credentials: DeviceCredentials) -> list[AccessDevice]:
        if credentials.id not in self.phonebooks:
            raise ApiError("phonebook failed")
        return list(self.phonebooks[credentials.id])


class LoadTargetsTests(unittest.TestCase):
    """Combining mobile devices with their phonebooks."""

    def test_load_targets(self) -> None:
        api = DummyApi(
            [MobileDevice("123", "Front", "2N IP", CREDS), MobileDevice("456", "No Creds")],
            {"7": [BUILDING_DOOR, NO_API_DOOR]},
        )
        targets, errors = load_targets(api, "tok")
        self.assertEqual(errors, [])
        self.assertEqual([target.id for target in targets], ["9001", "9002"])
        self.assertEqual(targets[0].mobile_id, "123")
        self.assertEqual(targets[0].credentials, CREDS)

    def test_load_targets_partial_error(self) -> None:
        other = DeviceCredentials("8", "pw2")
        api = DummyApi(
            [MobileDevice("123", "Front", "2N IP", CREDS), MobileDevice("456", "Back", "2N IP", other)],
            {"7": [BUILDING_DOOR]},
        )
        targets, errors = load_targets(api, "tok")
        self.assertEqual([target.id for target in targets], ["9001"])
        self.assertEqual(len(errors), 1)
        self.assertIn("Back (id 456)", errors[0])

    def test_load_targets_all_failed(self) -> None:
        api = DummyApi([MobileDevice("123", "Front", "2N IP", CREDS)], {})
        with self.assertRaisesRegex(My2nError, "could not load door devices"):
            load_targets(api, "tok")


class ResolveTargetTests(unittest.TestCase):
    """Door selector resolution."""

    def setUp(self) -> None:
        self.targets = [make_target(BUILDING_DOOR), make_target(NO_API_DOOR)]

    def test_by_id_name_and_row(self) -> None:
        self.assertEqual(resolve_target(self.targets, "9001").name, "Building Door")
        self.assertEqual(resolve_target(self.targets, "building door").id, "9001")
        self.assertEqual(resolve_target(self.targets, "2").id, "9002")

    def test_bad_selectors(self) -> None:
        for bad in ("missing", "3", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(My2nError):
                    resolve_target(self.targets, bad)

    def test_legacy_mobile_id(self) -> None:
        single = [make_target()]
        self.assertEqual(resolve_target(single, "123").id, "9001")
        with self.assertRaisesRegex(My2nError, "multiple door devices"):
            resolve_target(self.targets, "123")


class ChooseTargetTests(unittest.TestCase):
    """Open target selection rules."""

    def setUp(self) -> None:
        self.targets = [make_target(BUILDING_DOOR), make_target(NO_API_DOOR)]

    def test_cli_selector(self) -> None:
        self.assertEqual(choose_target_for_open(self.targets, "9001", None).id, "9001")

    def test_non_openable_rejected(self) -> None:
        with self.assertRaisesRegex(My2nError, "does not offer API door opening"):
            choose_target_for_open(self.targets, "9002", None)

    def test_stored_selector(self) -> None:
        single = [make_target()]
        self.assertEqual(choose_target_for_open(single, None, "123").id, "9001")

    def test_single_openable_auto_selected(self) -> None:
        self.assertEqual(choose_target_for_open(self.targets, None, None).id, "9001")

    def test_stored_selector_not_found(self) -> None:
        with self.assertRaisesRegex(My2nError, "stored default door device"):
            choose_target_for_open(self.targets, None, "nope")


class SwitchTests(unittest.TestCase):
    """Door switch formatting and selection."""

    def setUp(self) -> None:
        self.target = make_target()

    def test_format_switches(self) -> None:
        self.assertEqual(format_switches(self.target), "1 (Main), 2")
        self.assertEqual(format_switches(make_target(NO_API_DOOR)), "-")

    def test_choose_switch(self) -> None:
        self.assertEqual(choose_switch(self.target, None, None), 1)
        self.assertEqual(choose_switch(self.target, None, 2), 2)
        self.assertEqual(choose_switch(self.target, 2, 1), 2)

    def test_invalid_switch(self) -> None:
        with self.assertRaisesRegex(My2nError, "available switches"):
            choose_switch(self.target, 3, None)
        with self.assertRaisesRegex(My2nError, ">= 1"):
            choose_switch(self.target, 0, None)

    def test_defaults_to_lowest_when_one_missing(self) -> None:
        access = AccessDevice(
            id="1",
            name="Door",
            switches=(DoorSwitch(3), DoorSwitch(2)),
        )
        self.assertEqual(choose_switch(make_target(access), None, None), 2)

    def test_no_switch_metadata(self) -> None:
        access = AccessDevice(id="1", name="Door")
        self.assertEqual(choose_switch(make_target(access), None, None), 1)


class PrintTargetsTests(unittest.TestCase):
    """Table output."""

    def test_table(self) -> None:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            print_targets([make_target(BUILDING_DOOR), make_target(NO_API_DOOR)])
        output = buffer.getvalue()
        self.assertIn("Building Door", output)
        self.assertIn("1 (Main), 2", output)
        self.assertIn("yes", output)
        self.assertIn("no", output)

    def test_empty(self) -> None:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            print_targets([])
        self.assertIn("No door devices", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
