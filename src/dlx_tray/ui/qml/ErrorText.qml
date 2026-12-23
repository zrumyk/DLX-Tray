import QtQuick

// An error inside a dialog, read aloud when it appears.
ThemedText {
    visible: text
    color: Theme.danger
    wrapMode: Text.Wrap
    Accessible.role: Accessible.AlertMessage
    Accessible.name: text
    onVisibleChanged: if (visible) Accessible.announce(text, Accessible.Assertive)
}
