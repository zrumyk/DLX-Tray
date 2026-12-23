import QtQuick
import QtQuick.Controls.Basic

// The philological notes for the place at the cursor.
Rectangle {
    id: panel

    required property var controller
    required property var tools
    property string prefix
    // Beside the texts the user can drag the border. Below them the panel takes the whole width.
    property bool beside: true
    property real chosenWidth: 260
    property real largestWidth: 260

    visible: controller.text && (tools.ai_mode ? tools.inspector : controller.is_saved)

    radius: Theme.panelRadius
    color: Theme.surface
    border.width: notes.click.framed ? Theme.focusWidth : 1
    border.color: notes.click.framed ? Theme.ink : Theme.line

    PaneDivider {
        objectName: panel.prefix + "notes_divider"
        visible: panel.beside
        x: -width
        width: Theme.gapMedium
        height: parent.height
        onMoved: distance => panel.chosenWidth = Math.max(200, Math.min(panel.largestWidth, panel.width - distance))
    }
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
            onPressed: focusReason = Qt.MouseFocusReason
            readonly property ClickFocus click: ClickFocus {
                active: notes.activeFocus
                reason: notes.focusReason
            }
            Keys.onTabPressed: nextItemInFocusChain().forceActiveFocus(Qt.TabFocusReason)
            Keys.onBacktabPressed: nextItemInFocusChain(false).forceActiveFocus(Qt.BacktabFocusReason)
        }
    }
}
