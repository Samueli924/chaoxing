"""控制台日志颜色仅用于交互终端。"""
import io
import os
import unittest
from unittest.mock import Mock, patch

from api.logger import use_terminal_colors


class TerminalColorsTest(unittest.TestCase):
    @patch.dict(os.environ, {"NO_COLOR": ""})
    def test_terminal_and_redirection(self):
        self.assertTrue(use_terminal_colors(Mock(isatty=lambda: True)))
        self.assertFalse(use_terminal_colors(io.StringIO()))
        self.assertFalse(use_terminal_colors(None))
        self.assertFalse(use_terminal_colors(Mock(isatty=Mock(side_effect=OSError()))))
        closed = io.StringIO()
        closed.close()
        self.assertFalse(use_terminal_colors(closed))

    @patch.dict(os.environ, {"NO_COLOR": "1"})
    def test_explicit_opt_out(self):
        self.assertFalse(use_terminal_colors(Mock(isatty=lambda: True)))
