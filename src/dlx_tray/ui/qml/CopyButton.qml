import QtQuick

// Copies, and says so for a moment. Its width stays.
ActionButton {
    id: button

    property string label: qsTr("Copy")
    // Without room only the sign is shown.
    property bool bare: false
    property bool copied: false

    signal copyRequested

    glyph: copied ? "\uE73E" : "\uE8C8"
    text: bare ? "" : copied ? qsTr("Copied") : label
    hint: bare ? label : ""
    implicitWidth: bare ? implicitContentWidth + leftPadding + rightPadding : Math.ceil(Math.max(normal.advanceWidth, done.advanceWidth)) + 14 + Theme.gap + leftPadding + rightPadding + 2
    Accessible.name: label
    onClicked: {
        copyRequested();
        copied = true;
        back.restart();
        Accessible.announce(qsTr("Copied"));
        if (Theme.animated)
            change.restart();
    }

    Timer {
        id: back
        interval: 1500
        onTriggered: {
            button.copied = false;
            if (Theme.animated)
                change.restart();
        }
    }
    NumberAnimation {
        id: change
        target: button.contentItem
        property: "opacity"
        from: 0
        to: 1
        duration: Theme.quick
        easing.type: Easing.OutCubic
    }
    TextMetrics {
        id: normal
        font.family: Theme.textFont
        font.pixelSize: Theme.bodyText
        font.weight: button.primary ? Font.DemiBold : Font.Normal
        text: button.label
    }
    TextMetrics {
        id: done
        font: normal.font
        text: qsTr("Copied")
    }
}
