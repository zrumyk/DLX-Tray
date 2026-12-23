import QtQuick
import QtQuick.Layouts

ColumnLayout {
    id: page

    required property var shell
    readonly property var translation: shell.translation_controller

    spacing: Theme.gapMedium
    Component.onCompleted: source.takeFocus()

    Shortcut {
        sequences: ["Ctrl+Return", "Ctrl+Enter"]
        autoRepeat: false
        enabled: page.visible && page.translation.can_translate
        onActivated: page.shell.translate()
    }
    Rectangle {
        Layout.fillWidth: true
        Layout.fillHeight: true
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        ColumnLayout {
            width: (parent.width - 1) / 2
            height: parent.height
            spacing: 0

            TextPane {
                id: source
                objectName: "source_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                editorName: "source_text"
                label: qsTr("Source text")
                placeholder: qsTr("Enter text to translate")
                // Nothing may change while a translation or a file operation runs.
                locked: page.translation.is_loading || !page.translation.can_choose_languages
                insert: (start, end, text) => page.shell.insert_text(start, end, text)
                finishInput: () => page.shell.finish_input()
                paste: (start, end) => page.shell.paste_text(start, end)
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 10
                Layout.leftMargin: Theme.gapLarge
                spacing: Theme.gap

                ElidedText {
                    objectName: "counter"
                    Layout.fillWidth: true
                    text: page.translation.counter_text
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    hint: qsTr("Characters are counted in UTF-16 code units.")
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                    Accessible.description: hint
                }
                HintArea {
                    hint: page.translation.unavailable_text

                    ActionButton {
                        objectName: "translate"
                        primary: true
                        enabled: page.translation.can_translate
                        text: qsTr("Translate")
                        hint: page.translation.unavailable_text || qsTr("Translate (Ctrl+Enter)")
                        onClicked: page.shell.translate()
                    }
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 1
            height: parent.height
            color: Theme.line
        }
        ColumnLayout {
            anchors.right: parent.right
            width: (parent.width - 1) / 2
            height: parent.height
            spacing: 0

            TextPane {
                id: result
                objectName: "result_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                editorName: "result_text"
                label: qsTr("Translation result")
                placeholder: qsTr("Translation")
                readOnly: true
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 10
                layoutDirection: Qt.RightToLeft

                ActionButton {
                    objectName: "copy_result"
                    enabled: result.length > 0 && !page.translation.is_loading
                    glyph: "\uE8C8"
                    text: qsTr("Copy result")
                    onClicked: page.shell.copy_result()
                }
                Item {
                    Layout.fillWidth: true
                }
            }
        }
    }
    ProgressRow {
        Layout.fillWidth: true
        operations: page.shell.operations_controller
    }
}
