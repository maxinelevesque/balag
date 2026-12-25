"""Capture wheel build progress and echo it to the worker log."""


class LogTee:
    def __init__(self, log, stream):
        self.log, self.stream = log, stream

    def write(self, value):
        self.stream.write(value)
        return self.log.write(value)

    def flush(self):
        self.log.flush()
        self.stream.flush()
