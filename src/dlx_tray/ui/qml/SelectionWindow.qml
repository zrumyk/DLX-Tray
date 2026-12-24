import QtQuick
import QtQuick.Layouts

Window {
    id: root

    required property var controller

    width: controller.offers_ai ? 580 : 480
    height: 280
    minimumWidth: 480
    minimumHeight: 220
    title: qsTr("Selection translation")
    color: Theme.surface
    flags: Qt.Dialog | Qt.WindowStaysOnTopHint
    modality: Qt.ApplicationModal
    // The owner hides the window when the translation has stopped.
    onClosing: close => {
        close.accepted = false;
        controller.close();
    }

    Shortcut {
        sequences: [StandardKey.Cancel]
        onActivated: root.controller.close()
    }
    Connections {
        target: root.controller

        function onAnnounced(message: string): void {
            body.Accessible.announce(message);
        }
    }
    ColumnLayout {
        id: body
        anchors.fill: parent
        spacing: 0
        Accessible.role: Accessible.Dialog
        Accessible.name: root.title

        RowLayout {
            visible: root.controller.tone === "problem"
            Layout.margins: Theme.gapLarge
            Layout.bottomMargin: 0
            spacing: Theme.gap

            Icon {
                Layout.alignment: Qt.AlignTop
                size: 18
                text: "\uE7BA"
                color: Theme.warn
            }
            ThemedText {
                objectName: "selection_problem"
                Layout.fillWidth: true
                text: root.controller.message
                wrapMode: Text.Wrap
            }
        }
        ElidedText {
            objectName: "selection_language"
            visible: root.controller.translates && text
            Layout.fillWidth: true
            Layout.margins: Theme.gapLarge
            Layout.bottomMargin: 0
            text: root.controller.target_name
            font.family: Theme.displayFont
            font.pixelSize: Theme.readingText
            font.weight: Font.DemiBold
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        TextPane {
            objectName: "selection_pane"
            visible: root.controller.translates
            Layout.fillWidth: true
            Layout.fillHeight: true
            label: qsTr("Translation")
            placeholder: ""
            editorName: "selection_text"
            readOnly: true
            Component.onCompleted: if (visible) takeFocus()
        }
        Item {
            visible: !root.controller.translates
            Layout.fillHeight: true
        }
        ProgressLine {
            visible: root.controller.is_running
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapLarge
            Layout.rightMargin: Theme.gapLarge
            // A selection is one request, so nothing can be counted.
            operations: ({
                    value: 0,
                    maximum: 0
                })
        }
        TermHint {
            hint: root.controller.term_hint
            prefix: "selection_"
            visibleRows: 2
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapMedium
            Layout.rightMargin: Theme.gapMedium
        }
        RowLayout {
            Layout.margins: Theme.gapMedium
            Layout.leftMargin: Theme.gapLarge
            spacing: Theme.gap

            Icon {
                visible: status.text
                size: 13
                text: root.controller.tone === "done" ? "\uE73E" : "\uE916"
                color: root.controller.tone === "done" ? Theme.accent : Theme.warn
            }
            ElidedText {
                id: status
                objectName: "selection_status"
                Layout.fillWidth: true
                text: root.controller.tone === "problem" ? "" : root.controller.message
                color: Theme.muted
                font.pixelSize: Theme.noteText
            }
            ActionButton {
                objectName: "selection_ai"
                visible: root.controller.offers_ai
                enabled: root.controller.can_open_in_ai
                text: qsTr("Open in AI")
                onClicked: root.controller.open_in_ai()
            }
            ActionButton {
                objectName: "selection_close"
                text: qsTr("Close")
                focus: !root.controller.translates
                onClicked: root.controller.close()
            }
            ActionButton {
                objectName: "selection_copy"
                visible: root.controller.translates
                enabled: root.controller.can_copy
                primary: true
                glyph: "\uE8C8"
                text: qsTr("Copy")
                onClicked: root.controller.copy()
            }
        }
    }
}
