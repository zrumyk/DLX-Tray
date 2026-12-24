import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// A question inside the window. It closes only when its owner gets an answer.
Popup {
    id: dialog

    property string title
    property string message
    property string glyph: "\uE7BA"
    property color glyphColor: Theme.warn
    property real maximumWidth: 580
    // The control that gets the focus.
    property Item safeControl
    default property alias body: content.data

    signal escaped

    // Below the bar, where the window buttons stay in reach.
    readonly property real room: parent.height - Theme.barHeight

    x: Math.round((parent.width - width) / 2)
    y: Theme.barHeight + Math.round((room - height) / 2)
    width: Math.min(maximumWidth, parent.width - 2 * Theme.gapHuge)
    padding: Theme.gapHuge
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose
    // The new question can show the dialog before the other bindings have read it.
    onOpened: Qt.callLater(focusSafeControl)

    function focusSafeControl(): void {
        if (!visible)
            return;
        safeControl.forceActiveFocus(Qt.TabFocusReason);
        safeControl.Accessible.announce([title, message].filter(text => text).join(". "), Accessible.Assertive);
    }

    // The window buttons stay clear, because the window can still be moved and minimized.
    Overlay.modal: Item {
        Rectangle {
            width: parent.width - 3 * Theme.windowButtonWidth
            height: Theme.barHeight
            color: Theme.scrim
        }
        Rectangle {
            y: Theme.barHeight
            width: parent.width
            height: parent.height - y
            color: Theme.scrim
        }
    }
    background: Rectangle {
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.control
    }
    contentItem: ColumnLayout {
        id: content
        spacing: Theme.gapMedium
        Accessible.role: Accessible.Dialog
        Accessible.name: dialog.title
        Accessible.description: dialog.message
        Keys.onEscapePressed: dialog.escaped()

        RowLayout {
            spacing: Theme.gap

            Icon {
                visible: dialog.glyph
                text: dialog.glyph
                size: 20
                color: dialog.glyphColor
            }
            ThemedText {
                Layout.fillWidth: true
                text: dialog.title
                font.pixelSize: Theme.titleText
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                Accessible.role: Accessible.Heading
            }
        }
    }
}
