"""GroupService owns the group list and offers a small API."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from group_service import GroupService


class GroupServiceTest(unittest.TestCase):
    def test_crud_round_trip(self):
        service = GroupService()
        group = {"id": "g1", "name": "Bank", "members": ["aa", "bb"]}

        service.append(group)
        self.assertEqual(service.snapshot(), [group])
        self.assertIs(service.find("g1"), group)
        self.assertEqual(service.find_by_member("aa"), [group])

        self.assertTrue(service.remove("g1"))
        self.assertFalse(service.remove("g1"))
        self.assertEqual(service.snapshot(), [])

    def test_replace_keeps_the_list_identity(self):
        service = GroupService()
        original = service.groups
        service.replace([{"id": "g1"}])

        self.assertIs(service.groups, original)
        self.assertEqual(service.snapshot(), [{"id": "g1"}])

    def test_clear(self):
        service = GroupService()
        service.append({"id": "g1"})
        service.clear()
        self.assertEqual(service.groups, [])


if __name__ == "__main__":
    unittest.main()
