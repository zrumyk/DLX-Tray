import QtQuick

// The head of the sheet with a translation: its language, then the glossaries in what room is left.
Item {
    id: head

    required property var shell

    signal glossariesRequested

    implicitHeight: Theme.sheetHead

    LanguageHeading {
        id: targetHeading
        objectName: "target_languages"
        x: Theme.resultMargin - Theme.gap
        y: 8
        most: parent.width - x - 14 - Theme.gap - glossaryButton.width
        label: qsTr("Target language")
        model: head.shell.target_languages
        code: head.shell.translation_controller.target_code
        enabled: head.shell.translation_controller.can_choose_languages
        onChosen: code => head.shell.translation_controller.choose_target(code)
    }
    GlossaryButton {
        id: glossaryButton
        objectName: "glossary_button"
        anchors.right: parent.right
        anchors.rightMargin: 14
        y: 10
        glossaries: head.shell.glossary_panel
        // The name of the language goes first.
        collapsed: targetHeading.x + targetHeading.wanted + Theme.gap + fullWidth + 14 > parent.width
        onClicked: glossaryPanel.visible ? glossaryPanel.close() : glossaryPanel.open()

        GlossaryPanel {
            id: glossaryPanel
            objectName: "glossary_panel"
            x: glossaryButton.width - width
            y: glossaryButton.height + 6
            glossaries: head.shell.glossary_panel
            onAllRequested: head.glossariesRequested()
        }
    }
}
