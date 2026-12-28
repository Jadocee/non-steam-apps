# NonSteamApps

A Python 3.14 program that uses only the standard library, and shell installers, for SteamOS on a Steam Machine, a Steam Deck and a
Steam Frame. The code is in `src/lib/nonsteamapps`; [docs/development.md](docs/development.md) has the layout, how to add an app and
every check.

## Agents

- Use an agent only when it is necessary. Do the work directly wherever a few tool calls would do it.
- Never run an agent on a model higher than Opus 5.6, or at more than low effort. Lower models are fine.

## Tests

- Choose tests by necessity, appropriateness and relevance to what changed. Do not run every check by habit.
- Start with the test modules of the code that changed. Run more only where a change reaches further, such as a shared module.
- For a change to documents alone, run only the tests that read those documents, if there are any.
- Say which tests ran and which did not.

## Conventions

- Write in Australian English, formally and concisely.
- Do not comment code, except where a comment is necessary; docstrings are welcome.
- Tests never touch the real Steam, Plasma, session bus, systemd, network, `/etc` or `sudo`: use the stand-ins in `tests/_fakes.py`.
- Pull request descriptions have no testing section.
