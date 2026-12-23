"""Tests never touch the real desktop (AGENTS.md, rule 1). A real browser is on it, so in here there is none: a test that
forgets to bring its own fails, instead of opening tabs in front of whoever is using the PC."""
import webbrowser


def _none(url, *a, **k):
    raise AssertionError("a test tried to open a real browser")


webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = webbrowser.get = _none
