"""Rows that must survive a model refresh, and the panels' input edge cases."""
import os
import unittest

import shiboken6
import ui_support as S
from ui_support import Qt

from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest

from atree import ops

NOW = S.NOW


def child(item, name):
    return next(it for it in S.walk(item) if it.objectName() == name)


def ptr(obj):
    return shiboken6.getCppPointer(obj)[0]


class TaskRowsTest(unittest.TestCase):
    def test_open_editor_survives_a_tasks_refresh(self):
        b = S.make_backend()
        for text in ("alpha", "beta"):
            b.addTask(text)
        alpha = b.tasks[0]["id"]
        v = S.View(b)
        S.pump(100)
        beta = next(t for t in v.find_all("taskText") if t.property("text") == "beta")
        p = S.center(beta)
        QTest.mouseDClick(v.win, Qt.LeftButton, Qt.NoModifier, QPoint(int(p.x()), int(p.y())))
        S.pump(50)
        QTest.keyClick(v.win, Qt.Key_End)
        S.type_text(v.win, "XYZ")
        b.setTaskDone(alpha, True)          # tasksChanged while typing
        b._drop_ticked(alpha)               # the ticked task leaves the list
        S.pump(50)
        editors = [e for e in v.find_all("taskEditor") if e.isVisible()]
        self.assertEqual([e.property("text") for e in editors], ["betaXYZ"])
        QTest.keyClick(v.win, Qt.Key_Return)
        S.pump(50)
        self.assertEqual([t["text"] for t in b.tasks], ["betaXYZ"])
        self.assertEqual(v.all_warnings(), [])
        v.close()

    def test_entry_keeps_the_draft_when_the_task_is_not_saved(self):
        b = S.make_backend()
        os.makedirs(os.path.dirname(ops.TASKS_FILE), exist_ok=True)
        with open(ops.TASKS_FILE, "w") as f:
            f.write("{not json")
        v = S.View(b)
        S.pump(100)
        entry = v.find("taskEntry")
        p = S.center(entry)
        S.click(v.win, p.x(), p.y())
        S.type_text(v.win, "draft")
        QTest.keyClick(v.win, Qt.Key_Return)
        S.pump(50)
        self.assertEqual(entry.property("text"), "draft")
        os.unlink(ops.TASKS_FILE)
        QTest.keyClick(v.win, Qt.Key_Return)
        S.pump(50)
        self.assertEqual(entry.property("text"), "")
        self.assertEqual([t["text"] for t in b.tasks], ["draft"])
        v.close()


class TimerRowsTest(unittest.TestCase):
    ITEMS = [{"id": "t1", "label": "tea", "when": "4 min", "alarm": False, "fired": False, "soon": False},
             {"id": "t2", "label": "", "when": "0:42", "alarm": False, "fired": False, "soon": True}]

    def test_a_tick_keeps_the_rows_and_a_click_across_it(self):
        b = S.make_backend()
        timers = S.FakeTimers([dict(t) for t in self.ITEMS])
        v = S.View(b, timers=timers)
        S.pump(100)
        labels = v.find_all("timerLabel")
        before = {lab.property("text"): ptr(lab) for lab in labels}
        self.assertEqual(set(before), {"tea", "Timer"})
        row = next(lab for lab in labels if lab.property("text") == "Timer").parentItem()
        x = next(it for it in S.walk(row) if it.property("text") == "✕")
        S.mouse_move(v.win, *(lambda c: (c.x(), c.y()))(S.center(row)))
        c = S.center(x)
        QTest.mousePress(v.win, Qt.LeftButton, Qt.NoModifier, QPoint(int(c.x()), int(c.y())))
        timers._items = [self.ITEMS[0], dict(self.ITEMS[1], when="0:41")]
        timers.changed.emit()
        S.pump(0)
        QTest.mouseRelease(v.win, Qt.LeftButton, Qt.NoModifier, QPoint(int(c.x()), int(c.y())))
        S.pump(0)
        self.assertEqual(timers.removed, ["t2"])
        after = {lab.property("text"): ptr(lab) for lab in v.find_all("timerLabel")}
        self.assertEqual(after, before)
        whens = [it.property("text") for it in S.walk(v.find("timersPanel")) if it.property("text") in ("0:41", "0:42")]
        self.assertEqual(whens, ["0:41"])
        timers._items = [self.ITEMS[0]]
        timers.changed.emit()
        S.pump(0)
        self.assertEqual([lab.property("text") for lab in v.find_all("timerLabel")], ["tea"])
        self.assertEqual(v.all_warnings(), [])
        v.close()


class UsageRowTest(unittest.TestCase):
    def test_usage_refresh_keeps_the_blocks_and_the_drag(self):
        b = S.make_backend()
        groups = [{"key": "claude", "name": "Claude", "tokens": "1k"},
                  {"key": "codex", "name": "Codex", "tokens": "2k"}]
        b._usage = [dict(g) for g in groups]
        b.usageChanged.emit()
        v = S.View(b)
        S.pump(100)
        row = v.find("usageRow")

        def blocks():
            out = [it for it in row.childItems() if it.property("data_") is not None]
            return sorted(out, key=lambda it: it.x())

        order = next(it for it in row.childItems() if it.property("dragFrom") is not None)
        before = [ptr(it) for it in blocks()]
        self.assertEqual(len(before), 2)
        S.call(order, "begin", 0)
        b._usage = [dict(groups[0], tokens="1.5k"), groups[1]]
        b.usageChanged.emit()
        S.pump(0)
        self.assertEqual(order.property("dragFrom"), 0)
        self.assertEqual([ptr(it) for it in blocks()], before)
        self.assertEqual(blocks()[0].property("data_")["tokens"], "1.5k")
        self.assertEqual(v.all_warnings(), [])
        v.close()


if __name__ == "__main__":
    unittest.main()
