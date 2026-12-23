import QtQuick

// Tells whether a text field needs a frame. Like `visualFocus` of a button, only the keyboard shows
// one. After a click the cursor shows the focus.
QtObject {
    required property bool active
    required property int reason
    property bool clicked: false
    readonly property bool framed: active && !clicked

    // Other reasons, such as a return to the window or from a menu, keep the state.
    onReasonChanged: {
        if (reason === Qt.MouseFocusReason)
            clicked = true;
        else if ([Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason].includes(reason))
            clicked = false;
    }
}
