import QtQuick

// How panels and lists open. Without animations they are there at once.
// They close at once, because Qt gives the focus back only after a closing animation,
// which would take it from the place where the user already types.
Transition {
    NumberAnimation {
        property: "opacity"
        from: Theme.animated ? 0 : 1
        to: 1
        duration: Theme.animated ? 140 : 0
        easing.type: Easing.OutCubic
    }
    NumberAnimation {
        property: "scale"
        from: Theme.animated ? 0.97 : 1
        to: 1
        duration: Theme.animated ? 140 : 0
        easing.type: Easing.OutCubic
    }
}
