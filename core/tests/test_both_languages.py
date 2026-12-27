"""Every sentence Pebbo says or gives to a model exists in German and in English (decision 192).

The first tests read the source, so a sentence that is added in one language only fails here.
"""

from __future__ import annotations

import ast
import re
import string
from collections.abc import Iterator
from pathlib import Path

import pytest

import pebbo

SOURCE = Path(pebbo.__file__).parent
# Words that are in almost every German sentence and are no English words.
GERMAN = re.compile(
    r"[äöüÄÖÜ]|\b(?:ich|du|dir|dich|nicht|ist|das|der|dem|den|und|ein|eine|einen|keine|kein|noch|gerade|bitte|"
    r"wird|habe|hast|wurde|kann|von|für|mit|auf|heute|morgen|gestern|jeden|um|vor|nach|sag|sagte)\b",
    re.IGNORECASE,
)
PATTERN = re.compile(r"\\[bswdW]|\(\?")
# German that is no sentence of Pebbo's.
ELSEWHERE = {
    # Errors of the web interfaces. The control centre and the app show their own text for each.
    "control_api.py", "calendars/api.py", "calendars/sync.py", "phones.py", "approvals/api.py",
    "integrations_api.py", "providers/api.py", "providers/storage.py", "remote/api.py", "remote/storage.py",
    "remote/channel.py", "compute_api.py", "models_router.py", "delivery/api.py", "vault.py",
    # The commands, in English. Their options look like German: --data-dir.
    "__main__.py", "homestack/__main__.py", "settings.py", "setup/doctor.py", "setup/install.py",
    "setup/report.py", "mcp_names.py",
    # What a person may say, in both languages. Nobody is told any of it.
    "voice/forgetting.py", "voice/wake.py", "voice/named_fact.py", "voice/backchannel.py",
    "voice/refusals.py",
    "voice_consent.py", "routines/wording.py", "providers/privacy.py", "timers.py",
}  # fmt: skip


# The same for single constants, each by its module and its name.
CONSTANTS = {
    "calendars/storage.py": {"PermissionError"},
    "clock.py": {"MONTHS"},
    # Shown by a command, each with both languages in one text.
    "homestack/stack.py": {"NOT_RELEASED", "_STOP_FIRST", "_NO_REPAIR"},
    # Outside models get their instruction in German, which asks for the language of the question.
    "providers/wire.py": {"INSTRUCTION"},
    # What people call their own tasks and plans, in both languages.
    "lists.py": {"_NAMELESS"},
    # The phone shows its own text for each.
    "lists_api.py": {"GONE", "OUTDATED"},
    "remote/gate.py": {"NOT_FROM_OUTSIDE"},
    "restored.py": {"OLD_PAGE"},
    "routines/api.py": {"GONE", "OUTDATED", "NOT_CONFIRMED", "OLD_PAGE"},
    "routines/app_api.py": {"GONE", "OUTDATED", "NOT_YET", "REFUSED"},
    "routines/model.py": {"_EVERY_DAY", "_PARTICIPLES", "_FILLER"},
    "routines/tools.py": {"partition", "_would"},
    # The state of an integration. The control centre has an English text for each.
    "tools/mcp.py": {
        "AMBIGUOUS_NAMES", "NOT_LOCAL", "BAD_URL", "UNCLEAR", "NOT_FOUND", "UNREACHABLE", "TOKEN_REFUSED",
        "TOKEN_LOCKED", "EVERY_ENTITY", "ServerStatus", "CLEARTEXT", "PUBLIC_CLEARTEXT", "UNTRUSTED",
        "REDIRECTED", "PART_BLOCKED", "BY_HAND",
    },
    "tools/memory.py": {"sub"},
    # How people name a timer, in both languages.
    "tools/timers.py": {"_picked", "_named_timers"},
    "voice/summary.py": {"_SMALL_TALK", "_DECLINE"},
}  # fmt: skip


def modules() -> list[str]:
    files = (file.relative_to(SOURCE).as_posix() for file in SOURCE.rglob("*.py"))
    return sorted(file for file in files if file not in ELSEWHERE)


def name_of(node: ast.AST) -> str:
    """The name of what is called, assigned or defined here."""
    if isinstance(node, ast.FunctionDef):
        return node.name
    if isinstance(node, ast.Call):
        node = node.func
    elif isinstance(node, ast.Assign):
        node = node.targets[0]
    elif isinstance(node, ast.AnnAssign):
        node = node.target
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def phrases(tree: ast.AST) -> list[ast.Call]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and name_of(node) == "Phrase"]


def parts_of_phrases(tree: ast.AST) -> set[str]:
    """Names of the constants that a phrase is made of: ``Phrase(_GERMAN, _ENGLISH)``."""
    return {part.id for phrase in phrases(tree) for part in phrase.args if isinstance(part, ast.Name)}


def alone(node: ast.AST, fine: set[str]) -> Iterator[tuple[int, str]]:
    """German texts under this node that have no English one beside them."""
    if isinstance(node, (ast.Set, ast.Compare)) or name_of(node) in fine:
        return  # Words that are looked for, and what is known to be fine.
    if isinstance(node, ast.Dict):
        keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
        if not {"de", "en"} <= keys:
            for value in node.values:
                yield from alone(value, fine)
        return
    if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        for statement in node.body[1:] if ast.get_docstring(node) is not None else node.body:
            yield from alone(statement, fine)
        return
    text = ""
    if isinstance(node, ast.JoinedStr):
        text = "".join(str(part.value) for part in node.values if isinstance(part, ast.Constant))
    elif isinstance(node, ast.Constant):
        text = node.value if isinstance(node.value, str) else ""
    else:
        for child in ast.iter_child_nodes(node):
            yield from alone(child, fine)
    if GERMAN.search(text) and not PATTERN.search(text):
        yield node.lineno, text  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('SAY = "Das geht nicht."', True),
        ('def say(name):\n    return f"Ich kenne {name} noch."', True),
        ('raise ValueError("Bitte sag es noch einmal.")', True),
        ('SAY = {"de": "Das geht nicht."}', True),
        ('SAY = {"de": "Das geht nicht.", "en": "That is not possible."}', False),
        ('SAY = Phrase("Das geht nicht.", "That is not possible.")', False),
        ('"""Das ist eine Beschreibung."""', False),
        ('NO = re.compile(r"\\b(?:nicht|kein)\\b")', False),
    ],
)
def test_the_check_itself(source: str, found: bool) -> None:
    assert bool(list(alone(ast.parse(source), {"Phrase"}))) is found


@pytest.mark.parametrize("module", [name for name in modules() if name.startswith("tools/")])
def test_tools_keep_both_wordings_in_a_phrase(module: str) -> None:
    tree = ast.parse((SOURCE / module).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
            assert not {"de", "en"} <= keys, (module, node.lineno)


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("voice/assistant.py", {"FROM_BEFORE", "WHERE_TO_LOOK", "WHERE_LISTS_ARE", "_DONE_BEFORE"}),
        ("voice/assistant.py", {"FORGOT_TOO_LATE", "LEFT_UNDONE_BEFORE"}),
        ("timers.py", {"_ENDED"}),
        ("approvals/policy.py", {"_AWAY", "_NOTHING_DONE"}),
    ],
)
def test_spoken_notices_use_phrases(module: str, names: set[str]) -> None:
    tree = ast.parse((SOURCE / module).read_text("utf-8"))
    assert names <= {name_of(node) for node in tree.body if phrases(node)}


@pytest.mark.parametrize("module", modules())
def test_no_sentence_is_german_only(module: str) -> None:
    tree = ast.parse((SOURCE / module).read_text("utf-8"))
    fine = {"Phrase", "HTTPException", "PeerError"} | CONSTANTS.get(module, set()) | parts_of_phrases(tree)
    assert list(alone(tree, fine)) == [], "Write it as Phrase(german, english), see pebbo.languages"


EVERY_MODULE = sorted(file.relative_to(SOURCE).as_posix() for file in SOURCE.rglob("*.py"))


def written(part: ast.expr) -> str | None:
    """A text that stands in the source as it is."""
    try:
        text = ast.literal_eval(part)
    except ValueError:
        return None
    return text if isinstance(text, str) else None


def places(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def test_both_wordings_are_there_and_have_the_same_places() -> None:
    seen = 0
    for module in EVERY_MODULE:
        for phrase in phrases(ast.parse((SOURCE / module).read_text("utf-8"))):
            if not phrase.args or any(written(part) is None for part in phrase.args):
                continue
            where = f"{module}:{phrase.lineno}"
            german, english = (written(part) or "" for part in phrase.args)
            assert german.strip(" ,") == "" or english.strip(), where
            assert places(german) == places(english), where
            seen += 1
    assert seen > 400


def test_no_phrase_loses_its_english_on_the_way() -> None:
    """An f-string, ``str.join`` and ``str.format`` keep only the German text of a phrase."""
    trees = {module: ast.parse((SOURCE / module).read_text("utf-8")) for module in EVERY_MODULE}
    own = {
        module: {
            name_of(node)
            for node in tree.body
            if isinstance(node, ast.Assign) and name_of(node.value) == "Phrase"
        }
        for module, tree in trees.items()
    }
    every = set().union(*own.values())
    assert {"NOT_HEARD", "SAVE_QUESTION"} <= every
    lost = []
    trees.pop("voice/honesty.py")  # Its pattern names both wordings of the same two phrases.
    for module, tree in trees.items():
        taken = {
            name.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for name in node.names
        }
        constants = own[module] | (taken & every)
        for node in ast.walk(tree):
            inside: list[ast.AST] = []
            if isinstance(node, ast.FormattedValue):
                inside = [node.value]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                of = node.func.value
                if node.func.attr == "format":
                    inside = [of]
                elif node.func.attr == "join" and isinstance(of, ast.Constant):
                    inside = [*ast.walk(node.args[0])]
            names = [part for part in inside if isinstance(part, ast.Name) and part.id in constants]
            lost += [f"{module}:{name.lineno} {name.id}" for name in names]
    assert lost == []
