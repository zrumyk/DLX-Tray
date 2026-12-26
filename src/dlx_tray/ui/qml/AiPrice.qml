import QtQuick

// What the next translation with AI costs, or what a list has cost so far.
ThemedText {
    id: label

    required property var prices
    property bool brief: false
    property string spent

    text: spent ? qsTr("Together: %1").arg(spent) : brief ? prices.brief : prices.price
    color: Theme.muted
    font.pixelSize: Theme.noteText
    lineHeight: 0.95
    wrapMode: Text.Wrap
    maximumLineCount: 3
    elide: Text.ElideRight
    Accessible.role: Accessible.StaticText
    Accessible.name: text
}
