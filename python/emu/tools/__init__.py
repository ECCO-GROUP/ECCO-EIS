"""EMU's tools as run by `emu run`: one module per tool (samp, ...),
each asking 1.2a's questions with 1.2a's texts and giving the steps of
the run (emu.run.steps).
"""


class ToolAbort(Exception):
    """A tool stopped, as 1.2a's script does with `exit <status>`, after
    showing its own message.
    """

    def __init__(self, message, status=1):
        super().__init__(message)
        self.status = status
