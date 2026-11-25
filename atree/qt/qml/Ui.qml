pragma Singleton
import QtQuick

// Window-wide state shared by components living in different files.
QtObject {
    property var app: null
    property var tip: null
    property Item canvas: null
    property double childTapAt: 0

    function markTap() {
        childTapAt = Date.now()
        focusCanvas()
    }

    function recentChildTap() {
        var dt = Date.now() - childTapAt
        return dt >= 0 && dt < 250
    }

    function focusCanvas() {
        if (canvas && !canvas.activeFocus)
            canvas.forceActiveFocus()
    }

    function showTip(owner, text, delay) {
        if (tip)
            tip.ask(owner, text, delay)
    }

    // Brings a ListModel in line with ``items`` (objects with an ``id``), keyed by id: rows that
    // stay keep their delegates, so a refresh does not reset hover, a press or an open editor.
    // Each row holds ``key`` (the id) and the fields named in ``fields``, missing ones defaulted.
    function syncRows(model, items, fields) {
        for (var i = 0; i < items.length; i++) {
            var row = { key: String(items[i].id) }
            for (var f in fields) {
                var v = items[i][f]
                row[f] = v === undefined || v === null ? fields[f] : v
            }
            var j = i
            while (j < model.count && model.get(j).key !== row.key)
                j++
            if (j === model.count) {
                model.insert(i, row)
                continue
            }
            if (j !== i)
                model.move(j, i, 1)
            model.set(i, row)
        }
        if (model.count > items.length)
            model.remove(items.length, model.count - items.length)
    }

    function hideTip(owner) {
        if (tip)
            tip.drop(owner)
    }
}
