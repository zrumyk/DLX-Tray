import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The count of the text and what the translation while typing does.
RowLayout {
    id: row

    property string prefix
    property string count
    property string hint
    property var automatic: null
    readonly property string situation: automatic?.state ?? ""
    readonly property string note: automatic?.note ?? ""
    readonly property bool troubled: ["paused", "stopped", "too_long", "failed", "unavailable"].includes(situation)

    spacing: Theme.gapSmall

    Icon {
        Layout.alignment: Qt.AlignTop
        Layout.preferredHeight: line.height
        visible: row.note
        size: 13
        text: ({
                translating: "\uE895",
                current: "\uE73E",
                paused: "\uE916",
                stopped: "\uE916",
                failed: "\uE7BA",
                too_long: "\uE7BA"
            })[row.situation] ?? "\uE946"
        color: ["translating", "current"].includes(row.situation) ? Theme.accent : row.troubled ? Theme.warn : Theme.muted
    }
    ThemedText {
        id: words
        objectName: row.prefix + "counter"
        Layout.fillWidth: true
        // Two lines stay reserved without room for one, so the text does not move while the user types.
        Layout.minimumHeight: row.automatic && row.width < 380 ? 2 * line.height : line.height
        verticalAlignment: Text.AlignTop
        wrapMode: Text.Wrap
        text: [row.count, row.note].filter(part => part).join(" · ")
        color: Theme.muted
        font.pixelSize: Theme.noteText
        Accessible.role: Accessible.StaticText
        Accessible.name: text
        Accessible.description: row.hint
        ToolTip.visible: row.hint && pointer.hovered
        ToolTip.delay: 600
        ToolTip.text: row.hint

        HoverHandler {
            id: pointer
        }
        FontMetrics {
            id: line
            font: words.font
        }
    }
    Connections {
        target: row.automatic

        function onAnnounced(message: string): void {
            row.Accessible.announce(message);
        }
    }
}
