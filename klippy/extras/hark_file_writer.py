# Writes small state files on a thread of its own
#
# The K2 mounts /mnt/UDISK with "sync": every write, create and rename there
# waits for the flash. Done from the reactor that stops all of klippy for as
# long as it takes (0.14 s for a 343 byte file, 2.6 s for a print's flow log).
#
# Copyright (C) 2026  Grant Harkness
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging, os, threading


class FileWriter:
    """Replaces whole files, in the order asked for. While a file waits, a
    newer write to it takes its place."""

    def __init__(self):
        self.cond = threading.Condition()
        self.pending = {}       # path: (content, on_error), oldest first
        self.running = True
        self.thread = None

    def write(self, path, content, on_error=None):
        """content: the text, or a function that returns pieces of it (run on
        the writer's thread). on_error(exc) also runs on that thread."""
        with self.cond:
            if self.running:
                self.pending.pop(path, None)
                self.pending[path] = (content, on_error)
                if self.thread is None:
                    self.thread = threading.Thread(
                        target=self._run, name='hark_file_writer', daemon=True)
                    self.thread.start()
                self.cond.notify_all()
                return
        # Closed (klippy is on its way out): nothing left to hold up
        self._write(path, content, on_error)

    def close(self, timeout=10.):
        # klippy:disconnect: a restart reads these files again, so what is
        # queued has to be on the disk first
        with self.cond:
            self.running = False
            self.cond.notify_all()
            thread = self.thread
        if thread is not None:
            thread.join(timeout)

    def _run(self):
        while True:
            with self.cond:
                while not self.pending and self.running:
                    self.cond.wait()
                if not self.pending:
                    return
                path = next(iter(self.pending))
                content, on_error = self.pending.pop(path)
            self._write(path, content, on_error)

    def _write(self, path, content, on_error):
        tmp = path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                for piece in ((content,) if isinstance(content, str)
                              else content()):
                    f.write(piece)
            os.replace(tmp, path)
        except Exception as exc:
            logging.exception("hark_file_writer: could not write %s", path)
            if on_error is not None:
                on_error(exc)


def lookup_writer(printer):
    """The printer's one writer, made on first use."""
    writer = printer.lookup_object('hark_file_writer', None)
    if writer is None:
        writer = FileWriter()
        printer.add_object('hark_file_writer', writer)
        printer.register_event_handler('klippy:disconnect', writer.close)
    return writer
