import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The switch and the state of the translation while typing.
GridLayout {
    id: row

    required property var automatic
    property bool narrow: false
    readonly property string situation: automatic.state

    columns: narrow ? 1 : 2
    columnSpacing: Theme.gapHuge
    rowSpacing: 0

    HintArea {
        hint: row.automatic.locked || row.automatic.note

        ThemedCheck {
            id: option
            objectName: "translate_while_typing"
            readonly property string hint: qsTr("After each pause in typing, the text is sent to DLX without pressing Translate.")

            enabled: row.automatic.available && !row.automatic.locked
            checked: row.automatic.enabled
            text: qsTr("Translate while typing")
            Accessible.description: hint
            ToolTip.visible: hovered || visualFocus
            ToolTip.delay: 600
            ToolTip.text: hint
            onToggled: {
                row.automatic.set_enabled(checked);
                checked = Qt.binding(() => row.automatic.enabled);
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        Layout.leftMargin: row.narrow ? option.indicator.width + option.spacing : 0
        // One column keeps the place of the note, so the texts do not jump.
        Layout.minimumHeight: Theme.gapHuge
        spacing: Theme.gapSmall

        Icon {
            visible: note.text
            size: 13
            text: ({
                    translating: "\uE895",
                    current: "\uE73E",
                    paused: "\uE916",
                    stopped: "\uE916",
                    failed: "\uE7BA"
                })[row.situation] ?? "\uE946"
            color: ["translating", "current"].includes(row.situation) ? Theme.accent : ["paused", "stopped", "failed"].includes(row.situation) ? Theme.warn : Theme.muted
        }
        ElidedText {
            id: note
            objectName: "typing_note"
            Layout.fillWidth: true
            text: row.automatic.note
            color: Theme.muted
            font.pixelSize: Theme.noteText
            Accessible.role: Accessible.StaticText
            Accessible.name: text
            Accessible.ignored: !text
        }
    }
    Connections {
        target: row.automatic

        function onAnnounced(message: string): void {
            row.Accessible.announce(message);
        }
    }
}
