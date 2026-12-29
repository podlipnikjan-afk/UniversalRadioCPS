"""Lastni gonilniki Universal Radio CPS za postaje, ki jih CHIRP nima (slog CHIRP, registrirani v CHIRP imenik)."""


def register():
    from . import baofeng_5rhpro, baofeng_bfh802  # noqa: F401  (registracija ob uvozu)
