import QtQuick

Text {
    property int size: 16

    font.family: Theme.iconFont
    font.pixelSize: size
    color: Theme.ink
    textFormat: Text.PlainText
    horizontalAlignment: Text.AlignHCenter
    verticalAlignment: Text.AlignVCenter
    Accessible.ignored: true
}
