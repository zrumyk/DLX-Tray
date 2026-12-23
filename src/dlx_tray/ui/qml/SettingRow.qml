import QtQuick
import QtQuick.Layouts

// One setting: its label, its control and an explanation. A narrow page puts them in one column.
GridLayout {
    id: row

    property string label
    property string note
    property bool narrow: false
    readonly property int labelWidth: 250
    default property alias control: slot.data

    Layout.fillWidth: true
    columns: narrow ? 1 : 2
    columnSpacing: Theme.gapMedium
    rowSpacing: Theme.gapSmall

    ThemedText {
        Layout.preferredWidth: row.narrow ? -1 : row.labelWidth
        Layout.alignment: Qt.AlignTop
        Layout.minimumHeight: row.narrow ? 0 : Theme.controlHeight
        text: row.label
        opacity: row.enabled ? 1 : Theme.disabledOpacity
        wrapMode: Text.Wrap
        verticalAlignment: Text.AlignVCenter
        // The control has the same name.
        Accessible.ignored: true
    }
    ColumnLayout {
        Layout.fillWidth: true
        // A long note wraps instead of widening the row.
        Layout.preferredWidth: slot.implicitWidth
        spacing: Theme.gapSmall

        RowLayout {
            id: slot
            spacing: Theme.gap
        }
        ThemedText {
            Layout.fillWidth: true
            visible: text
            text: row.note
            color: Theme.muted
            font.pixelSize: Theme.noteText
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
    }
}
