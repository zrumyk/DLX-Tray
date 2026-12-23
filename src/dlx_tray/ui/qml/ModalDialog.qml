import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// A question inside the window. It closes only when its owner gets an answer.
Popup {
    id: dialog

    property string title
    property string message
    // The control that gets the focus.
    property Item safeControl
    default property alias body: content.data

    signal escaped

    anchors.centerIn: parent
    width: Math.min(580, parent.width - 2 * Theme.gapHuge)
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
        safeControl.Accessible.announce(title + ". " + message, Accessible.Assertive);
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
                text: "\uE7BA"
                size: 20
                color: Theme.warn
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
