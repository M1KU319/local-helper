"""Data-only responses of an offline Agent. No matching or inference here."""


def decision(action="none", topics=()):
    return dict(source=1, action=action, target="cloud" if action in ("review", "pause") else "source",
                topics=list(topics))


ORDINARY = decision()
LOCAL = decision("local")
PAUSE = decision("pause")
REVIEW = decision("review")
