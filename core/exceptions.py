"""Errori da mostrare all'utente, ciascuno con il suo codice di uscita."""


class SqlToolkitError(Exception):
    exit_code = 1

    def __init__(self, message: str, user_message: str = "") -> None:
        super().__init__(message)
        self.user_message = user_message or message


class GraphvizNotFoundError(SqlToolkitError):
    exit_code = 7

    def __init__(self) -> None:
        super().__init__(
            "Per PNG e SVG serve Graphviz, che non è nel PATH.\n"
            "  Windows : winget install Graphviz.Graphviz\n"
            "  macOS   : brew install graphviz\n"
            "  Debian  : sudo apt install graphviz"
        )
