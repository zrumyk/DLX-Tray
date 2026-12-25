pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Names what stays in the original language, and why.
ModalDialog {
    id: dialog

    required property var parts

    signal answered

    parent: Overlay.overlay
    title: qsTr("What stays as it is")
    glyph: "\uE946"
    glyphColor: Theme.accent
    safeControl: done
    onEscaped: answered()

    Repeater {
        model: dialog.parts

        RowLayout {
            id: line

            required property var modelData

            Layout.fillWidth: true
            spacing: Theme.gapMedium
            Accessible.role: Accessible.StaticText
            Accessible.name: `${modelData.count} ${modelData.name}. ${modelData.reason}`

            ThemedText {
                Layout.preferredWidth: Math.max(28, implicitWidth)
                Layout.alignment: Qt.AlignTop
                horizontalAlignment: Text.AlignRight
                text: line.modelData.count
                font.weight: Font.DemiBold
                Accessible.ignored: true
            }
            ColumnLayout {
                spacing: 0

                ThemedText {
                    Layout.fillWidth: true
                    text: line.modelData.name
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
                ThemedText {
                    Layout.fillWidth: true
                    text: line.modelData.reason
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
            }
        }
    }
    ActionButton {
        id: done
        objectName: "left_close"
        Layout.alignment: Qt.AlignRight
        Layout.topMargin: Theme.gapSmall
        primary: true
        text: qsTr("Close")
        onClicked: dialog.answered()
    }
}
