import struct
import unittest

import _paths
from nonsteamapps import vdf


def cstr(text: str) -> bytes:
    return text.encode("utf-8") + b"\x00"


def int32(key: str, value: int) -> bytes:
    return bytes([vdf.INT32]) + cstr(key) + struct.pack("<i", value)


def string(key: str, value: str) -> bytes:
    return bytes([vdf.STRING]) + cstr(key) + cstr(value)


def mapping(key: str, body: bytes) -> bytes:
    return bytes([vdf.MAP]) + cstr(key) + body + bytes([vdf.END])


STEAM_WRITTEN = mapping(
    "shortcuts",
    mapping(
        "0",
        int32("appid", -1234567890)
        + string("AppName", "Some Game")
        + string("Exe", '"/opt/game/run.sh"')
        + string("StartDir", '"/opt/game/"')
        + string("icon", "")
        + string("ShortcutPath", "")
        + string("LaunchOptions", "--fullscreen")
        + int32("IsHidden", 0)
        + int32("AllowDesktopConfig", 1)
        + int32("AllowOverlay", 1)
        + int32("OpenVR", 0)
        + int32("Devkit", 0)
        + string("DevkitGameID", "")
        + int32("DevkitOverrideAppID", 0)
        + int32("LastPlayTime", 1700000000)
        + string("FlatpakAppID", "")
        + mapping("tags", string("0", "Favorite")),
    ),
) + bytes([vdf.END])


class BinaryVdfTests(unittest.TestCase):
    def test_round_trip_is_byte_identical(self):
        root = vdf.loads_binary(STEAM_WRITTEN)
        self.assertEqual(vdf.dumps_binary(root), STEAM_WRITTEN)

    def test_decodes_nested_values(self):
        root = vdf.loads_binary(STEAM_WRITTEN)
        entry = root.get("shortcuts").get("0")
        self.assertEqual(entry.get("appid"), -1234567890)
        self.assertEqual(entry.get("LaunchOptions"), "--fullscreen")
        self.assertEqual(entry.get("tags").get("0"), "Favorite")

    def test_every_value_type_round_trips(self):
        body = (
            int32("int", -5)
            + bytes([vdf.FLOAT32]) + cstr("float") + struct.pack("<f", 1.5)
            + bytes([vdf.POINTER]) + cstr("pointer") + struct.pack("<I", 7)
            + bytes([vdf.WSTRING]) + cstr("wide") + "wïde".encode("utf-16-le") + b"\x00\x00"
            + bytes([vdf.COLOR]) + cstr("color") + struct.pack("<I", 0xFF00FF00)
            + bytes([vdf.UINT64]) + cstr("uint64") + struct.pack("<Q", 2 ** 63 + 5)
            + bytes([vdf.INT64]) + cstr("int64") + struct.pack("<q", -(2 ** 40))
            + string("text", "naïve ✓")
        )
        data = mapping("root", body) + bytes([vdf.END])
        root = vdf.loads_binary(data)
        values = root.get("root").to_dict()
        self.assertEqual(values["float"], 1.5)
        self.assertEqual(values["wide"], "wïde")
        self.assertEqual(values["uint64"], 2 ** 63 + 5)
        self.assertEqual(values["text"], "naïve ✓")
        self.assertEqual(vdf.dumps_binary(root), data)

    def test_invalid_utf8_is_preserved(self):
        data = mapping("shortcuts", bytes([vdf.STRING]) + cstr("name") + b"caf\xe9\x00") + bytes([vdf.END])
        self.assertEqual(vdf.dumps_binary(vdf.loads_binary(data)), data)

    def test_missing_final_terminator_is_tolerated(self):
        root = vdf.loads_binary(STEAM_WRITTEN[:-1])
        self.assertIn("shortcuts", root)

    def test_data_cut_short_or_going_on_in_zeros_raises(self):
        for rest in (b"", bytes(40), bytes(8192)):
            with self.subTest(rest=len(rest)), self.assertRaises(vdf.VdfError):
                vdf.loads_binary(STEAM_WRITTEN[:40] + rest)

    def test_unknown_type_raises(self):
        with self.assertRaises(vdf.VdfError):
            vdf.loads_binary(b"\x09bad\x00\x08")

    def test_keys_are_case_insensitive_and_keep_spelling(self):
        node = vdf.KeyValues()
        node.set("AppName", "One")
        node.set("appname", "Two")
        self.assertEqual(list(node), ["AppName"])
        self.assertEqual(node.get("APPNAME"), "Two")
        self.assertTrue(node.remove("appNAME"))
        self.assertNotIn("AppName", node)

    def test_set_keeps_existing_numeric_type(self):
        node = vdf.KeyValues()
        node.set("big", 1, vdf.UINT64)
        node.set("big", 2)
        self.assertEqual(node.type_of("big"), vdf.UINT64)
        node.set("big", "text")
        self.assertEqual(node.type_of("big"), vdf.STRING)

    def test_out_of_range_value_is_rejected_on_encode(self):
        node = vdf.KeyValues()
        node.set("n", 2 ** 40, vdf.INT32)
        with self.assertRaises(vdf.VdfError):
            vdf.dumps_binary(node)


LOGINUSERS = r'''
"users"
{
	// the most recent account wins
	"76561197960287930"
	{
		"AccountName"		"deck_user"
		"PersonaName"		"Deck \"User\""
		"MostRecent"		"1"
		"Timestamp"		"1761500000"
	}
	"76561198000000000"
	{
		"AccountName"		"other"
		"MostRecent"		"0"
		"Timestamp"		"1761000000" [$LINUX]
	}
}
'''


class TextVdfTests(unittest.TestCase):
    def test_parses_loginusers(self):
        root = vdf.loads_text(LOGINUSERS)
        users = root.get("users")
        first = users.get("76561197960287930")
        self.assertEqual(first.get("PersonaName"), 'Deck "User"')
        self.assertEqual(first.get("mostrecent"), "1")
        self.assertEqual(users.get("76561198000000000").get("Timestamp"), "1761000000")

    def test_a_byte_order_mark_is_ignored(self):
        root = vdf.loads_text('\ufeff"controller_mappings"\n{\n\t"title"\t"#Title"\n}\n')
        self.assertEqual(root.get("controller_mappings").get("title"), "#Title")

    def test_unbalanced_braces_raise(self):
        with self.assertRaises(vdf.VdfError):
            vdf.loads_text('"a" { "b" "c"')
        with self.assertRaises(vdf.VdfError):
            vdf.loads_text('"a" "b" }')


class EditBlockTests(unittest.TestCase):
    """The rest of a file stays as it is, whatever its layout."""

    def edit(self, text, *path, key="new", value="1"):
        def change(block):
            return block.remove(key) if value is None else block.set(key, value) or True
        return vdf.edit_block(text, path, change)

    def test_a_missing_block_is_added_at_the_end_of_the_last_one_there(self):
        text = '"Store"\n{\n\t"a"\t"1"\n\t"Software"\n\t{\n\t}\n}\n'
        self.assertEqual(self.edit(text, "store", "software", "Valve", "Steam"),
                         '"Store"\n{\n\t"a"\t"1"\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n'
                         '\t\t\t\t"new"\t\t"1"\n\t\t\t}\n\t\t}\n\t}\n}\n')

    def test_the_first_of_two_blocks_of_a_name_is_the_one_steam_reads(self):
        text = '// { "\n"Store"  { "x" "y" [$X360]\n "Steam" { "a" "1" } "Steam" { "b" "2" } } // }\n'
        edited = self.edit(text, "Store", "Steam")
        self.assertEqual(edited, '// { "\n"Store"  { "x" "y" [$X360]\n "Steam"\n\t{\n\t\t"a"\t\t"1"\n\t\t"new"\t\t"1"\n\t} "Steam" { "b" "2" } } // }\n')
        self.assertEqual(self.edit(edited, "Store", "Steam", key="A", value=None).count('"a"'), 0)

    def test_a_block_left_empty_goes_and_a_block_of_that_name_elsewhere_stays(self):
        text = '"Store"\n{\n\t"Other"\n\t{\n\t\t"Steam"\n\t\t{\n\t\t\t"new"\t\t"1"\n\t\t}\n\t}\n\t"b"\t\t"2"\n}\n'
        added = self.edit(text, "Store", "Steam")
        self.assertEqual(added.count('"Steam"'), 2)
        self.assertEqual(self.edit(added, "Store", "Steam", value=None), text)
        self.assertEqual(self.edit('"Store" { "Steam" { "new" "1" } "b" "2" }', "Store", "Steam", value=None), '"Store" {  "b" "2" }')

    def test_nothing_changed_is_none(self):
        self.assertIsNone(self.edit('"Store" { "Steam" { "a" "1" } }', "Store", "Steam", value=None))

    def test_a_file_of_another_kind_or_a_damaged_one_is_refused(self):
        for text in ("", '"Other" { "Store" { } }', '"Store" "Steam"', '"Store" { "Steam" {', '"Store" { "Steam" }', '} "Store" { }', '"Store" { "a'):
            with self.subTest(text=text), self.assertRaises(vdf.VdfError):
                self.edit(text, "Store", "Steam")


class PairsVdfTests(unittest.TestCase):
    def test_pairs_keep_repeated_keys_order_and_quotes(self):
        text = '\ufeff"controller_mappings"\n{\n\t"group" { "id" "0" }\n\t"group" { "id" "1" }\n\t"title" "A \\"B\\""\n}\n'
        pairs = vdf.loads_pairs(text)
        self.assertEqual(pairs, [("controller_mappings", [("group", [("id", "0")]), ("group", [("id", "1")]), ("title", 'A "B"')])])
        self.assertEqual(vdf.loads_pairs(vdf.dumps_text(pairs)), pairs)

    def test_malformed_pairs_raise(self):
        for broken in ('"a" {', '"a" }', '"a"', '"a" { "b" }'):
            with self.subTest(broken=broken), self.assertRaises(vdf.VdfError):
                vdf.loads_pairs(broken)
