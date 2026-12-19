"""The ``mpw`` command (Phase B, unit B5; interface spec section 10). It imports only ``api``.

    mpw refresh | price <text> | free | deals | discount | promo | batch | provider [<id>] | status
    options, anywhere on the line: --json, --db PATH

With ``--json`` standard output is exactly one envelope and one newline, for every outcome: the API's
return value with sorted keys, compact separators and UTF-8. Without it the same content is printed as
plain text, which is not a contract. Exit status: 0 when ``ok`` is true, 2 for a command line that
cannot be read, 1 for any other error.
"""

from __future__ import annotations

import json
import sys

from model_price_watcher import api

USAGE = ("usage: mpw [--json] [--db PATH] <command>\n"
         "commands: refresh, price <text>, free, deals [--watchlist], watchlist [list|add <model>|remove <model>|clear|check], "
         "discount, promo, batch, provider [<id>], status")
_WITH_DATABASE = {"refresh": "refresh", "free": "free", "deals": "deals", "status": "providers",
                  "provider": "providers"}                 # the command and the function of ``api`` it calls
_NO_SOURCE = {"discount": "discounts", "promo": "promos", "batch": "batch"}


class _Unreadable(Exception):
    """The command line cannot be read; the text says why."""


def _read(arguments: list[str]):
    """The options and the call of one command line, as (json, call), or ``_Unreadable``."""
    as_json, watchlist_only, database, words, rest = False, False, None, [], list(arguments)
    while rest:
        word = rest.pop(0)
        if word == "--json":
            as_json = True
        elif word == "--watchlist":
            watchlist_only = True
        elif word == "--db" or word.startswith("--db="):
            if database is not None:
                raise _Unreadable("--db is given more than once")
            if word == "--db":
                if not rest or rest[0].startswith("-"):    # a path that begins with - is given as --db=PATH
                    raise _Unreadable("--db needs a path")
                database = rest.pop(0)
            else:
                database = word[len("--db="):]
            if not database:
                raise _Unreadable("--db needs a path")
        elif word.startswith("-"):
            raise _Unreadable(f"unknown option {word}")
        else:
            words.append(word)
    if not words:
        raise _Unreadable("no command is given")
    command, given = words[0], words[1:]
    if watchlist_only and command != "deals":
        raise _Unreadable("--watchlist is only valid with deals")
    if command == "price":
        if len(given) != 1:
            raise _Unreadable("price needs exactly one text")
        return as_json, lambda: api.price(given[0], database)
    if command == "provider" and len(given) == 1:
        return as_json, lambda: api.provider(given[0], database)
    if command == "deals":
        if given:
            raise _Unreadable("deals takes no further word")
        if watchlist_only:
            return as_json, lambda: api.deals(database, watchlist_only=True)
        return as_json, lambda: api.deals(database)
    if command == "watchlist":
        if not given or (len(given) == 1 and given[0] == "list"):
            return as_json, lambda: api.watchlist(database)
        sub, args = given[0], given[1:]
        if sub == "add":
            if len(args) != 1:
                raise _Unreadable("watchlist add needs exactly one model")
            return as_json, lambda: api.watchlist_add(args[0], database)
        if sub == "remove":
            if len(args) != 1:
                raise _Unreadable("watchlist remove needs exactly one model")
            return as_json, lambda: api.watchlist_remove(args[0], database)
        if sub == "clear":
            if args:
                raise _Unreadable("watchlist clear takes no further word")
            return as_json, lambda: api.watchlist_clear(database)
        if sub == "check":
            if args:
                raise _Unreadable("watchlist check takes no further word")
            return as_json, lambda: api.watchlist_check(database)
        raise _Unreadable(f"unknown watchlist subcommand {sub}")
    if command not in _WITH_DATABASE and command not in _NO_SOURCE:
        raise _Unreadable(f"unknown command {command}")
    if given:
        raise _Unreadable(f"{command} takes no further word")
    if command in _WITH_DATABASE:
        return as_json, lambda: getattr(api, _WITH_DATABASE[command])(database)
    return as_json, lambda: getattr(api, _NO_SOURCE[command])()


def written(answer: dict) -> str:
    """The written form of an envelope: sorted keys, compact separators, no escape of other scripts."""
    return json.dumps(answer, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _text(value, depth: int = 0) -> list[str]:
    """The same content as indented plain text: one line for each value, in the order of the answer."""
    pad, lines = "  " * depth, []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{key}:")
                lines.extend(_text(item, depth + 1))
            else:
                lines.append(f"{pad}{key}: {_word(item)}")
    else:
        for item in value:
            if isinstance(item, (dict, list)) and item:
                head, *rest = _text(item, depth + 1)
                lines.append(f"{pad}- {head.lstrip()}")
                lines.extend(rest)
            else:
                lines.append(f"{pad}- {_word(item)}")
    return lines


def _word(value) -> str:
    if value is None:
        return "none"
    if value is True or value is False:
        return "yes" if value else "no"
    if isinstance(value, (dict, list)):
        return "none"                                      # an empty list or object
    return str(value)


def main(arguments: list[str] | None = None, stdout=None, stderr=None) -> int:
    """Run one command line and return its exit status. Nothing is raised for any command line."""
    arguments = sys.argv[1:] if arguments is None else list(arguments)
    stdout, stderr = stdout or sys.stdout, stderr or sys.stderr
    as_json = "--json" in arguments
    try:
        as_json, call = _read(arguments)
    except _Unreadable as failure:
        if as_json:
            stdout.write(written(api.unreadable(f"{failure}; {USAGE}")) + "\n")
        else:
            stderr.write(f"mpw: {failure}\n{USAGE}\n")
        return 2
    answer = call()
    stdout.write((written(answer) if as_json else "\n".join(_text(answer))) + "\n")
    return 0 if answer["ok"] else 1


def entry() -> None:
    """The console entry point."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())


if __name__ == "__main__":
    entry()
