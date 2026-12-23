import QtQuick

InputField {
    id: field

    leftPadding: Theme.controlHeight
    Keys.onEscapePressed: event => text ? clear() : event.accepted = false

    Icon {
        x: 10
        height: parent.height
        text: "\uE721"
        color: Theme.muted
    }
}
