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


class DetailsPanelTest(unittest.TestCase):
    def test_short_window_scrolls_the_details_above_the_buttons(self):
        b = S.make_backend()
        cwd = "/w/" + "/".join(["a-rather-long-folder-name"] * 8)
        b.apply_scan([S.talk("a", cwd, NOW, branch="feature/" + "x" * 120)])
        v = S.View(b, size=(900, 500))
        b.select("claude:a", False)
        S.pump(300)
        details = v.find("detailsPanel")
        self.assertGreaterEqual(child(details, "promptWell").height(), 60)
        buttons = child(details, "detailsButtons")
        scroll = child(details, "detailsScroll")
        self.assertLessEqual(S.scene_rect(scroll).bottom(), S.scene_rect(buttons).top())
        self.assertGreater(scroll.property("contentHeight"), scroll.height())
        self.assertEqual(v.all_warnings(), [])
        v.close()

    def test_prompt_scroll_starts_at_the_top_for_a_new_selection(self):
        b = S.make_backend()
        long = "\n".join("line %d" % i for i in range(200))
        b.apply_scan([S.talk("a", "/w/a", NOW, first_msg=long), S.talk("b", "/w/a", NOW - 1, first_msg=long)])
        v = S.View(b)
        b.select("claude:a", False)
        S.pump(300)
        prompt = v.find("detailsPrompt")
        flick = prompt.parentItem().parentItem()
        flick.setProperty("contentY", 300)
        b.select("claude:b", False)
        S.pump(100)
        self.assertEqual(flick.property("contentY"), 0)
        v.close()


class FitAnimationTest(unittest.TestCase):
    def test_zoom_during_fit_is_not_undone(self):
        b = S.make_backend()
        b.apply_scan([S.talk("a%d" % i, "/w/c%d" % i, NOW - i) for i in range(6)])
        v = S.View(b)
        S.pump(500)
        tree, world = v.find("treeCanvas"), v.find("world")
        world.setProperty("scale", 2.0)
        world.setProperty("x", -300)
        S.qml_eval(tree, "fit(false)")
        self.assertTrue(tree.property("fitting"))
        S.pump(80)
        S.qml_eval(tree, "zoomAt(200, 200, 1.4)")
        zoomed = (world.property("scale"), world.property("x"), world.property("y"))
        S.pump(600)
        self.assertEqual((world.property("scale"), world.property("x"), world.property("y")), zoomed)
        v.close()


class ArchivedShortcutTest(unittest.TestCase):
    def test_c_copies_nothing_for_an_archived_talk(self):
        b = S.make_backend()
        b.setFilter("archived", True)
        b.apply_scan([S.talk("a", "/w/a", NOW), S.talk("old", "/w/a", NOW - 10, archived=True)])
        spawned = []
        b._spawn = lambda job, done: spawned.append(job)
        v = S.View(b)
        S.pump(300)
        v.find("treeCanvas").forceActiveFocus()
        b.select("claude:old", False)
        S.pump(50)
        QTest.keyClick(v.win, Qt.Key_C)
        S.pump(50)
        self.assertEqual(spawned, [])
        b.select("claude:a", False)
        S.pump(50)
        QTest.keyClick(v.win, Qt.Key_C)
        S.pump(50)
        self.assertEqual(len(spawned), 1)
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
