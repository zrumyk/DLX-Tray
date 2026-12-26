import QtQuick

// The sign under a translation by AI: which key has answered and what it cost.
Rectangle {
    id: sign

    // Its words, the short ones, and whether money was spent. Empty without a translation by AI.
    required property var cost
    property bool brief: false
    readonly property string words: cost.text === undefined ? "" : brief ? cost.brief || qsTr("AI") : cost.text ? qsTr("AI · %1").arg(cost.text) : qsTr("AI")

    visible: words
    implicitWidth: label.implicitWidth + 16
    implicitHeight: 22
    radius: 6
    color: Theme.surface
    border.width: cost.paid || Theme.contrast ? 1 : 0
    border.color: Theme.gold
    Accessible.role: Accessible.StaticText
    Accessible.name: cost.text ? qsTr("AI · %1").arg(cost.text) : qsTr("AI")

    ThemedText {
        id: label
        x: 8
        width: Math.max(0, parent.width - 2 * x)
        height: parent.height
        elide: Text.ElideRight
        text: sign.words
        font.pixelSize: Theme.smallText
        Accessible.ignored: true
    }
}
