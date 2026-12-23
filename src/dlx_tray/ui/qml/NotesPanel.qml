import QtQuick
import QtQuick.Controls.Basic

// The philological notes for the place at the cursor.
Rectangle {
    id: panel

    required property var controller
    required property var tools
    property string prefix

    visible: controller.text && (tools.ai_mode ? tools.inspector : controller.is_saved)

    radius: Theme.panelRadius
    color: Theme.surface
    border.width: notes.activeFocus ? Theme.focusWidth : 1
    border.color: notes.activeFocus ? Theme.ink : Theme.line

    ScrollView {
        anchors.fill: parent
        anchors.margins: Theme.focusWidth
        contentWidth: availableWidth

        TextArea {
            id: notes
            objectName: panel.prefix + "notes_text"
            text: panel.controller.text
            readOnly: true
            padding: Theme.gapLarge
            wrapMode: TextEdit.Wrap
            textFormat: TextEdit.PlainText
            selectByMouse: true
            selectByKeyboard: true
            color: Theme.ink
            selectionColor: Theme.accent
            selectedTextColor: Theme.accentInk
            font.family: Theme.textFont
            font.pixelSize: Theme.bodyText
            background: null
            Accessible.name: qsTr("Philological notes")
            Keys.onTabPressed: nextItemInFocusChain().forceActiveFocus(Qt.TabFocusReason)
            Keys.onBacktabPressed: nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
        }
    }
}
