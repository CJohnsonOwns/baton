"""How the light around the icon moves with your voice (drawn by overlay/voice.js), and changing it by asking:
"next look", "another voice effect", "ribbon look". The choice is kept in data/look.txt."""
import logging
import re
from typing import Optional

log = logging.getLogger("baton.looks")

LOOKS = ("eclipse", "ribbon", "ripples")
_THING = r"(?:look|effect|effects|vfx|glow|animation|visual|visuals|visualizer|style)"
_WHOSE = r"(?:(?:voice|talking|speaking|mic|microphone|icon|baton) )"
_NEXT = re.compile(rf"^(?:(?:show me|give me|try|use) )?(?:the |a |an)?(?:next|another|different|new|other) {_WHOSE}?{_THING}$|"
                   rf"^(?:change|switch|swap) (?:the |my |your )?{_WHOSE}{_THING}$|"
                   rf"^(?:change|switch|swap) (?:the |my |your ){_THING} (?:of|on|around) (?:the|my|your) (?:voice|icon|mic|microphone)$")
_NAMED = re.compile(rf"^(?:(?:use|try|show me|give me|switch to|change to|go back to|back to|put on) )?(?:the )?(eclipse|ribbons?|ripples?) {_WHOSE}?{_THING}$|"
                    rf"^{_WHOSE}{_THING} (eclipse|ribbons?|ripples?)$")


class Looks:
    def __init__(self, path, stage):
        self.path, self.stage = path, stage
        try:
            name = path.read_text("utf-8").strip()
        except OSError:
            name = ""
        self.name = name if name in LOOKS else LOOKS[0]
        stage.set(look=self.name)

    def asked(self, text: str) -> Optional[str]:
        """The look these (cleaned) words ask for, or None if they are about something else."""
        if _NEXT.match(text):
            return LOOKS[(LOOKS.index(self.name) + 1) % len(LOOKS)]
        m = _NAMED.match(text)
        if m:
            word = m.group(1) or m.group(2)
            return next(n for n in LOOKS if n.rstrip("s") == word.rstrip("s"))
        return None

    def wear(self, name: str) -> tuple[str, str]:
        self.name = name
        self.stage.set(look=name)
        try:
            self.path.write_text(name, "utf-8")
        except OSError as e:
            log.warning("the look was not saved: %s", e)
        return "say", name.capitalize()
