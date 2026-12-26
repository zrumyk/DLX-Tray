import QtQuick

// Says in letters that something is translated with AI, so the colour is not needed.
Rectangle {
    id: sign

    property bool small: false
    // On the bar, or on a page.
    property bool onBar: true
    readonly property color ink: onBar ? Theme.aiSignInk : Theme.aiInk

    implicitWidth: letters.implicitWidth + (small ? 6 : 10)
    implicitHeight: small ? 13 : 18
    radius: small ? 4 : 5
    color: onBar ? Theme.aiSign : Theme.ai
    border.width: Theme.contrast ? 1 : 0
    border.color: ink

    ThemedText {
        id: letters
        anchors.centerIn: parent
        text: qsTr("AI")
        font.pixelSize: sign.small ? 9 : 11
        font.weight: Font.DemiBold
        color: sign.ink
        Accessible.ignored: true
    }
}
