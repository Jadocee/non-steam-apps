"""README.md and the pages in docs/ held to the program they describe."""

import contextlib
import io
import re
import unittest

import _paths
from nonsteamapps import apps, cli, config

README = _paths.ROOT / "README.md"
DOCS = _paths.ROOT / "docs"


def text(page):
    return page.read_text(encoding="utf-8")


def anchors(page):
    """What a link can name after ``#`` in ``page``: its headings, as GitHub writes them."""
    found = []
    for heading in re.findall(r"^#+ (.+)$", re.sub(r"(?ms)^```.*?^```$", "", text(page)), re.M):
        name = re.sub(r"[^\w\- ]", "", re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).lower()).replace(" ", "-")
        found.append(f"{name}-{found.count(name)}" if name in found else name)
    return found


def rows(page, heading):
    """The rows of the first table under ``heading`` in ``page``, each a list of its cells."""
    section = text(page).split(f"\n## {heading}\n", 1)[1]
    table = section[section.index("\n| "):].strip().split("\n\n", 1)[0].splitlines()
    return [[cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]] for line in table[2:]]


def help_for(*command):
    """What ``--help`` prints for a command, or for ``nonsteamapps`` itself."""
    with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.suppress(SystemExit):
        cli.build_parser().parse_args([*command, "--help"])
    return output.getvalue()


def options(line):
    return set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", line))


class DocumentTests(unittest.TestCase):
    def test_every_link_leads_to_a_page_and_to_a_heading_in_it(self):
        for page in (README, *DOCS.rglob("*.md")):
            for target in re.findall(r"\]\(([^)\s]+)\)", text(page)):
                if re.match(r"[a-z]+:", target):
                    continue
                name, _, anchor = target.partition("#")
                other = (page.parent / name).resolve() if name else page
                with self.subTest(page=page.name, target=target):
                    self.assertTrue(other.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(other))

    def test_the_programs_own_link_leads_to_a_heading(self):
        name, _, anchor = apps.PROTECTING.partition("/blob/main/")[2].partition("#")
        self.assertIn(anchor, anchors(_paths.ROOT / name))

    def test_every_app_is_listed_with_where_it_comes_from_and_where_its_data_is(self):
        overview = text(README).split("\n## ", 1)[0]
        table = {name.strip("*"): source for name, _, source, _ in (
            [cell.strip() for cell in line.split("|")[1:-1]] for line in overview.splitlines() if line.startswith("| **"))}
        data = dict(rows(DOCS / "data-and-privacy.md", "Several Steam accounts"))
        for app in apps.APPS:
            with self.subTest(app.name):
                self.assertIn(f"**{app.name}**", overview)
                if app.flatpak and not app.from_source:
                    self.assertIn(f"`{app.flatpak}`", table[app.name])
                self.assertTrue(any(app.name in names.split(", ") for names in data))

    def test_every_setting_is_listed_with_its_default(self):
        listed = {name.strip("`"): default.strip("`") for name, default, _ in rows(README, "Configuration")}
        self.assertEqual(listed, {name: default or cli.DEFAULT_COLLECTION for name, (_, default) in config.SETTINGS.items()})

    def test_every_command_and_option_named_is_one(self):
        known = {command: options(help_for(command)) for command in re.findall(r"^    ([a-z-]+) ", help_for(), re.M)}
        listed = text(README).split("\n## Commands\n", 1)[1].split("```")[1]
        self.assertEqual(set(re.findall(r"^nonsteamapps ([a-z-]+)", listed, re.M)), set(known))
        for page in (README, *DOCS.glob("*.md")):
            for command, line in re.findall(r"nonsteamapps ([a-z-]+)([^`\n]*)", text(page)):
                if command in known and command != "launch":
                    with self.subTest(page=page.name, command=command + line):
                        self.assertLessEqual(options(line), known[command])
        for heading, commands in (("Install", ["install"]), ("Uninstall", ["uninstall", "remove"])):
            for row in rows(README, heading):
                self.assertLessEqual(options(row[0]), set().union(*(known[command] for command in commands)))

    def test_the_messages_troubleshooting_starts_from_are_the_programs(self):
        program = "".join(text(module) for module in (_paths.LIB / "nonsteamapps").glob("*.py"))
        for message in re.findall(r'\*\*"([^"]+)"', text(DOCS / "troubleshooting.md")):
            self.assertTrue(message in program, message)


if __name__ == "__main__":
    unittest.main()
