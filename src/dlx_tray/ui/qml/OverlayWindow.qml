pragma ComponentBehavior: Bound
import QtQuick

// Shows a region of the screen in its place, first as it was and then translated.
Window {
    id: root

    required property var view
    required property rect pictureArea
    // The largest size of the bar. It is as wide as its content.
    required property rect barArea
    required property rect noteArea
    required property real pixelScale
    required property bool animated
    readonly property color labelBackground: Theme.surface
    readonly property color labelInk: Theme.ink
    readonly property bool finished: view.stage === "done"
    readonly property bool translated: finished && !view.original
    readonly property int appearTime: 260
    // Milliseconds since the translation arrived.
    property real elapsed: animated ? 0 : appearTime

    function share(start: real, length: real): real {
        const part = Math.max(0, Math.min(1, (elapsed - start) / length));
        return 1 - Math.pow(1 - part, 3);
    }

    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
    title: qsTr("Translation over the screen")
    color: "transparent"
    onClosing: close => {
        close.accepted = false;
        view.dismiss();
    }
    onFinishedChanged: if (finished && animated) appear.restart()

    NumberAnimation {
        id: appear
        target: root
        property: "elapsed"
        from: 0
        to: root.appearTime
        duration: root.appearTime
    }
    Connections {
        target: root.view

        function onAnnounced(message: string): void {
            body.Accessible.announce(message);
        }
    }
    FocusScope {
        id: body
        objectName: "overlay_body"
        anchors.fill: parent
        focus: true
        Accessible.role: Accessible.Dialog
        Accessible.name: root.title
        Accessible.description: root.finished ? root.view.text : root.view.message
        Keys.onPressed: event => {
            const copies = event.matches(StandardKey.Copy);
            if (event.isAutoRepeat || event.modifiers & ~Qt.KeypadModifier && !copies)
                return;
            event.accepted = true;
            if (copies)
                root.view.copy();
            else if (event.key === Qt.Key_Escape)
                root.view.dismiss();
            else if (event.key === Qt.Key_Space)
                root.view.show_original();
            else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                root.view.edit();
            else
                event.accepted = false;
        }

        Item {
            id: region
            x: root.pictureArea.x
            y: root.pictureArea.y
            width: root.pictureArea.width
            height: root.pictureArea.height

            Image {
                anchors.fill: parent
                source: root.view.picture
                cache: false
            }
            // The old text fades first, so that two texts never overlap.
            Image {
                visible: root.translated
                anchors.fill: parent
                opacity: root.share(0, 100)
                source: root.view.cleaned_picture
                cache: false
            }
            Repeater {
                model: root.view.texts

                Item {
                    id: place

                    required property var modelData
                    required property int index
                    readonly property real part: root.share(70 + Math.min(index * 20, 60), 130)

                    visible: root.translated
                    x: modelData.x / root.pixelScale
                    y: modelData.y / root.pixelScale + 5 * (1 - part)
                    width: modelData.width / root.pixelScale
                    height: modelData.height / root.pixelScale
                    opacity: part

                    Image {
                        anchors.fill: parent
                        source: place.modelData.picture
                        cache: false
                    }
                    Rectangle {
                        visible: place.modelData.doubtful
                        y: parent.height
                        width: parent.width
                        height: 2
                        color: Theme.warn
                    }
                    HoverHandler {
                        id: pointer
                        enabled: place.modelData.cut
                        onHoveredChanged: {
                            if (hovered) {
                                tip.place = place;
                                tip.text = place.modelData.text;
                            } else if (tip.place === place) {
                                tip.place = null;
                            }
                        }
                    }
                }
            }
            Rectangle {
                anchors.fill: parent
                anchors.margins: -border.width
                color: "transparent"
                border.width: 2
                border.color: root.view.tone === "problem" ? Theme.warn : Theme.accent
            }
            Rectangle {
                id: runner

                property real position: 0
                readonly property real start: position * (parent.width + length) - length
                readonly property real length: Math.min(140, parent.width)

                visible: root.view.waiting && root.animated
                x: Math.max(0, start)
                y: parent.height - height
                width: Math.max(0, Math.min(parent.width, start + length) - x)
                height: 3
                color: Theme.accent

                NumberAnimation on position {
                    running: runner.visible
                    loops: Animation.Infinite
                    from: 0
                    to: 1
                    duration: 1100
                }
            }
            // The whole text of a place that was too small for it.
            Rectangle {
                id: tip
                objectName: "overlay_tip"

                property Item place: null
                property string text

                visible: place !== null && root.translated
                x: place ? Math.max(0, Math.min(place.x, parent.width - width)) : 0
                y: place ? place.y + place.height + 6 + height <= parent.height ? place.y + place.height + 6 : Math.max(0, place.y - height - 6) : 0
                width: Math.min(parent.width, whole.implicitWidth + 2 * Theme.gapMedium)
                height: whole.height + 2 * Theme.gap
                radius: Theme.radius
                color: Theme.surface
                border.color: Theme.control

                ThemedText {
                    id: whole
                    x: Theme.gapMedium
                    y: Theme.gap
                    width: parent.width - 2 * Theme.gapMedium
                    wrapMode: Text.Wrap
                    text: tip.text
                }
            }
        }
        Rectangle {
            objectName: "overlay_note"
            visible: root.view.lacks_terms
            x: root.noteArea.x
            y: root.noteArea.y
            width: Math.min(root.noteArea.width, noteRow.implicitWidth + 2 * Theme.gapMedium)
            height: root.noteArea.height
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.control

            Row {
                id: noteRow
                x: Theme.gapMedium
                height: parent.height
                spacing: Theme.gap

                Icon {
                    height: parent.height
                    size: 13
                    text: "\uE82D"
                    color: Theme.accent
                }
                ThemedText {
                    height: parent.height
                    width: Math.min(implicitWidth, root.noteArea.width - 50)
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    text: qsTr("Some glossary terms were not used")
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
            }
        }
        Rectangle {
            id: bar
            objectName: "overlay_bar"

            // Without room the buttons show only their icons.
            readonly property bool roomy: root.barArea.width >= 600
            readonly property real buttonsWidth: actions.implicitWidth

            x: root.barArea.x
            y: root.barArea.y
            width: Math.min(root.barArea.width, row.implicitWidth + 2 * Theme.gap)
            height: root.barArea.height
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.control

            Row {
                id: row
                x: Theme.gap
                height: parent.height
                spacing: Theme.gapSmall

                Icon {
                    height: parent.height
                    width: 22
                    size: 14
                    text: root.view.tone === "problem" ? "\uE7BA" : root.view.tone === "wait" ? "\uE916" : "\uE73E"
                    color: root.view.tone === "problem" ? Theme.warn : Theme.accent
                }
                ElidedText {
                    id: status
                    objectName: "overlay_status"
                    showsHint: false
                    height: parent.height
                    width: Math.min(implicitWidth, root.barArea.width - bar.buttonsWidth - 22 - 4 * Theme.gap) + Theme.gap
                    text: root.view.message
                    font.pixelSize: Theme.noteText
                }
                Row {
                    id: actions
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.gapSmall

                    ActionButton {
                        objectName: "overlay_retry"
                        showsHint: false
                        visible: root.view.stage === "failed"
                        primary: true
                        glyph: "\uE72C"
                        text: bar.roomy ? qsTr("Try again") : ""
                        hint: text ? "" : qsTr("Try again")
                        onClicked: root.view.retry()
                    }
                    ActionButton {
                        objectName: "overlay_original"
                        showsHint: false
                        visible: root.finished
                        quiet: true
                        glyph: "\uE7B3"
                        text: bar.roomy ? hint : ""
                        hint: root.view.original ? qsTr("Translation") : qsTr("Original")
                        onClicked: root.view.show_original()
                    }
                    ActionButton {
                        objectName: "overlay_copy"
                        showsHint: false
                        visible: root.view.can_copy
                        quiet: true
                        glyph: "\uE8C8"
                        text: bar.roomy ? qsTr("Copy") : ""
                        hint: text ? "" : qsTr("Copy")
                        onClicked: root.view.copy()
                    }
                    ActionButton {
                        objectName: "overlay_edit"
                        showsHint: false
                        visible: root.view.can_edit
                        quiet: true
                        glyph: root.view.stage === "empty" ? "\uE8A7" : "\uE70F"
                        text: bar.roomy ? hint : ""
                        hint: root.view.stage === "empty" ? qsTr("Open in DLX Tray") : qsTr("Edit")
                        onClicked: root.view.edit()
                    }
                    ActionButton {
                        objectName: "overlay_close"
                        showsHint: false
                        quiet: true
                        glyph: "\uE711"
                        hint: qsTr("Close (Esc)")
                        onClicked: root.view.dismiss()
                    }
                }
            }
        }
    }
}
