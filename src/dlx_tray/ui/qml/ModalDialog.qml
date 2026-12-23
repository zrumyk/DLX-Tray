import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts
import QtQuick.Templates as T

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
    // A dialog that a clicked button opened shows no frame, like the button itself.
    property bool clicked: false
    default property alias body: content.data

    signal escaped

    anchors.centerIn: parent
    width: Math.min(maximumWidth, parent.width - 2 * Theme.gapHuge)
    padding: Theme.gapHuge
    modal: true
    focus: true
    closePolicy: Popup.NoAutoClose
    // The new question can show the dialog before the other bindings have read it.
    onAboutToShow: clicked = (parent.Window.activeFocusItem as T.Control)?.visualFocus === false
    onOpened: Qt.callLater(focusSafeControl)

    function focusSafeControl(): void {
        if (!visible)
            return;
        const reason = clicked ? Qt.MouseFocusReason : Qt.TabFocusReason;
        safeControl.forceActiveFocus(reason);
        // A dialog that opens again already has its focus, which keeps the reason of the popup.
        const button = safeControl as T.Control;
        if (button)
            button.focusReason = reason;
        safeControl.Accessible.announce([title, message].filter(text => text).join(". "), Accessible.Assertive);
    }

    Overlay.modal: Rectangle {
        color: Theme.scrim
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
