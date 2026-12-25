pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// Shows a region of the screen in its place, first as it was and then translated.
Window {
    id: root

    required property var view
    required property rect pictureArea
    // The largest size of the bar. It is as wide as its content.
    required property rect barArea
    required property rect noteArea
    required property rect choicesArea
    required property real pixelScale
    required property bool animated
    readonly property color labelBackground: Theme.surface
    readonly property color labelInk: Theme.ink
    readonly property bool translated: view.translated && !view.original
    readonly property int drawing: view.drawing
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
    onDrawingChanged: if (animated) appear.restart()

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
        Accessible.description: root.view.stage === "done" ? root.view.text : root.view.message
        Keys.onPressed: event => {
            const copies = event.matches(StandardKey.Copy);
            if (event.isAutoRepeat || event.modifiers & ~Qt.KeypadModifier && !copies)
                return;
            event.accepted = true;
            if (copies)
                root.view.copy();
            else if (event.key === Qt.Key_Escape)
                root.view.escape();
            else if ((event.key === Qt.Key_R || event.nativeScanCode === Theme.scanCodeR) && (!root.view.choosing || root.view.offered))
                root.view.repeat();
            else if (event.key === Qt.Key_L || event.nativeScanCode === Theme.scanCodeL)
                root.view.show_languages("target");
            else if (event.key === Qt.Key_S || event.nativeScanCode === Theme.scanCodeS)
                root.view.show_languages("source");
            else if (event.key === Qt.Key_X || event.nativeScanCode === Theme.scanCodeX)
                root.view.swap();
            else if (event.key === Qt.Key_K || event.nativeScanCode === Theme.scanCodeK)
                root.view.keep_language();
            else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && root.view.suggested_name)
                root.view.read_as_suggested();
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
            id: note
            objectName: "overlay_note"
            // Beside the bar, which is above it or below it.
            readonly property bool below: root.noteArea.y > bar.y

            visible: root.view.note
            x: Math.max(root.noteArea.x, Math.min(root.pictureArea.x, root.noteArea.x + root.noteArea.width - width))
            y: below ? root.noteArea.y : root.noteArea.y + root.noteArea.height - height
            width: Math.min(root.noteArea.width, noteRow.implicitWidth + 2 * Theme.gapMedium)
            height: Math.min(root.noteArea.height, noteText.implicitHeight + 2 * Theme.gap)
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: root.view.tone === "problem" ? Theme.warn : Theme.control

            Row {
                id: noteRow
                x: Theme.gapMedium
                height: parent.height
                spacing: Theme.gap

                Icon {
                    height: parent.height
                    size: 13
                    text: root.view.tone === "problem" ? "\uE7BA" : root.view.stage === "done" && root.view.lacks_terms ? "\uE82D" : "\uE946"
                    color: root.view.tone === "problem" ? Theme.warn : Theme.accent
                }
                ThemedText {
                    id: noteText
                    height: parent.height
                    width: Math.min(implicitWidth, root.noteArea.width - 50)
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                    text: root.view.note
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
            }
        }
        Rectangle {
            id: bar
            objectName: "overlay_bar"

            // Without room for the labels the buttons show only their icons.
            readonly property real labelledWidth: retry.fullWidth + original.fullWidth + copy.fullWidth + edit.fullWidth + repeat.fullWidth + suggested.fullWidth + keep.fullWidth
            readonly property real otherWidth: 22 + source.width + swap.width + language.width + 34 + 11 * Theme.gapSmall + 2 * Theme.gap
            // On the narrowest bar even the names of the languages are too long.
            readonly property bool tight: root.barArea.width < 700
            readonly property bool roomy: root.barArea.width >= labelledWidth + otherWidth + (status.text ? Math.min(status.implicitWidth, 200) + Theme.gap : 0)

            // Under the region, unless it would leave the screen there.
            x: Math.max(root.barArea.x, Math.min(root.pictureArea.x, root.barArea.x + root.barArea.width - width))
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
                    visible: text
                    width: Math.min(implicitWidth + Theme.gap, Math.max(0, root.barArea.width - actions.implicitWidth - source.width - swap.width - language.width - 22 - 6 * Theme.gap))
                    text: root.view.status
                    font.pixelSize: Theme.noteText
                }
                ActionButton {
                    id: source
                    objectName: "overlay_source"
                    anchors.verticalCenter: parent.verticalCenter
                    showsHint: false
                    text: bar.tight ? root.view.source_short : root.view.source_name
                    opensList: true
                    current: root.view.choosing === "source"
                    Accessible.name: qsTr("Language of the text: %1").arg(root.view.source_name)
                    onClicked: root.view.show_languages(root.view.choosing === "source" ? "" : "source")
                }
                ActionButton {
                    id: swap
                    objectName: "overlay_swap"
                    anchors.verticalCenter: parent.verticalCenter
                    showsHint: false
                    quiet: true
                    enabled: root.view.can_swap
                    glyph: "\uE8AB"
                    glyphColor: enabled ? Theme.accent : Theme.muted
                    hint: qsTr("Swap the languages (X)")
                    onClicked: root.view.swap()
                }
                ActionButton {
                    id: language
                    objectName: "overlay_language"
                    anchors.verticalCenter: parent.verticalCenter
                    showsHint: false
                    text: bar.tight ? root.view.target_code : root.view.target_name
                    opensList: true
                    current: root.view.choosing === "target"
                    Accessible.name: qsTr("Translate into: %1").arg(root.view.target_name)
                    onClicked: root.view.show_languages(root.view.choosing === "target" ? "" : "target")
                }
                Row {
                    id: actions
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: Theme.gapSmall

                    BarButton {
                        id: suggested
                        objectName: "overlay_suggested"
                        visible: root.view.suggested_name
                        primary: true
                        quiet: false
                        // An icon could not name the language.
                        text: qsTr("Read as %1").arg(bar.tight ? root.view.suggested_code : root.view.suggested_name)
                        label: qsTr("Read as %1").arg(root.view.suggested_name)
                        Accessible.name: label
                        onClicked: root.view.read_as_suggested()
                    }
                    BarButton {
                        id: keep
                        objectName: "overlay_keep"
                        visible: root.view.can_keep
                        glyph: "\uE8FB"
                        label: qsTr("Translate anyway (K)")
                        onClicked: root.view.keep_language()
                    }
                    BarButton {
                        id: retry
                        objectName: "overlay_retry"
                        visible: root.view.stage === "failed"
                        primary: true
                        quiet: false
                        glyph: "\uE72C"
                        label: qsTr("Try again")
                        onClicked: root.view.retry()
                    }
                    BarButton {
                        id: original
                        objectName: "overlay_original"
                        visible: root.view.translated
                        glyph: "\uE7B3"
                        label: root.view.original ? qsTr("Translation") : qsTr("Original")
                        onClicked: root.view.show_original()
                    }
                    BarButton {
                        id: copy
                        objectName: "overlay_copy"
                        visible: root.view.can_copy
                        glyph: "\uE8C8"
                        label: qsTr("Copy")
                        onClicked: root.view.copy()
                    }
                    BarButton {
                        id: edit
                        objectName: "overlay_edit"
                        visible: root.view.can_edit
                        glyph: root.view.stage === "empty" ? "\uE8A7" : "\uE70F"
                        label: root.view.stage === "empty" ? qsTr("Open in DLX Tray") : qsTr("Edit")
                        onClicked: root.view.edit()
                    }
                    BarButton {
                        id: repeat
                        objectName: "overlay_repeat"
                        // The same icon as Try again, which goes first.
                        visible: root.view.stage !== "failed"
                        glyph: "\uE72C"
                        label: qsTr("Again (R)")
                        onClicked: root.view.repeat()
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
        Rectangle {
            id: choices
            objectName: "overlay_languages"
            visible: root.view.choosing !== ""
            // Beside the bar, on the side where there is room, and past a message there.
            readonly property bool below: root.choicesArea.y > bar.y
            readonly property real taken: note.visible && note.below === below ? note.height + Theme.gap + Theme.gapSmall : 0
            readonly property Item owner: root.view.choosing === "source" ? source : language

            x: Math.max(root.choicesArea.x, Math.min(bar.x + row.x + owner.x, root.choicesArea.x + root.choicesArea.width - width))
            y: below ? root.choicesArea.y + taken : root.choicesArea.y + root.choicesArea.height - taken - height
            width: Math.min(260, root.choicesArea.width)
            height: Math.min(root.choicesArea.height - taken, list.count * 34 + 2 * Theme.gapSmall)
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.control
            // One list can take the place of the other.
            readonly property string choice: root.view.choosing
            readonly property bool offered: root.view.offered

            function markChosen(): void {
                // Nobody has asked for an offered list yet, so Enter must not choose from it.
                list.currentIndex = root.view.offered ? -1 : root.view.languages.findIndex(item => item.code === root.view.chosen_code);
                list.positionViewAtIndex(Math.max(0, list.currentIndex), ListView.Center);
            }

            onOfferedChanged: if (choice && !offered)
                markChosen()
            onChoiceChanged: {
                if (choice) {
                    markChosen();
                    list.forceActiveFocus(Qt.PopupFocusReason);
                } else {
                    // Otherwise the scope would give the focus back to the list.
                    list.focus = false;
                    body.forceActiveFocus(Qt.PopupFocusReason);
                }
            }

            ListView {
                id: list
                objectName: "overlay_language_list"
                anchors.fill: parent
                anchors.margins: Theme.gapSmall
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                model: root.view.languages
                Accessible.role: Accessible.List
                Accessible.name: root.view.choosing === "source" ? qsTr("Language of the text") : qsTr("Translate into")
                ScrollBar.vertical: ScrollBar {}
                Keys.onPressed: event => {
                    if (event.modifiers & Qt.AltModifier)
                        return;
                    const moves = [Qt.Key_Escape, Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End].includes(event.key);
                    if (root.view.offered && !moves && currentIndex < 0) {
                        event.accepted = false;
                        return;
                    }
                    // Nothing else may reach the keys of the view.
                    event.accepted = true;
                    if (event.key === Qt.Key_Escape)
                        root.view.escape();
                    else if (event.key === Qt.Key_Up)
                        currentIndex = Math.max(0, currentIndex - 1);
                    else if (event.key === Qt.Key_Down)
                        incrementCurrentIndex();
                    else if (event.key === Qt.Key_Home)
                        currentIndex = 0;
                    else if (event.key === Qt.Key_End)
                        currentIndex = count - 1;
                    else if ([Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space].includes(event.key) && !event.isAutoRepeat)
                        root.view.choose_language(root.view.languages[currentIndex].code);
                }

                delegate: Rectangle {
                    id: choice

                    required property var modelData
                    required property int index
                    readonly property bool chosen: modelData.code === root.view.chosen_code

                    width: list.width
                    height: 34
                    radius: Theme.radius
                    color: ListView.isCurrentItem ? Theme.accentSoft : choicePointer.hovered ? Theme.hover : "transparent"
                    border.width: ListView.isCurrentItem ? Theme.currentFrame : 0
                    border.color: Theme.ink
                    Accessible.role: Accessible.ListItem
                    Accessible.name: modelData.name
                    Accessible.selected: chosen
                    Accessible.focused: ListView.isCurrentItem
                    Accessible.onPressAction: root.view.choose_language(modelData.code)

                    ThemedText {
                        x: Theme.gapMedium
                        width: parent.width - x - 30
                        height: parent.height
                        elide: Text.ElideRight
                        text: choice.modelData.name
                        font.weight: choice.chosen ? Font.DemiBold : Font.Normal
                        Accessible.ignored: true
                    }
                    Icon {
                        visible: choice.chosen
                        anchors.right: parent.right
                        anchors.rightMargin: Theme.gapMedium
                        height: parent.height
                        size: 12
                        text: "\uE73E"
                        color: Theme.accent
                    }
                    HoverHandler {
                        id: choicePointer
                    }
                    TapHandler {
                        onTapped: root.view.choose_language(choice.modelData.code)
                    }
                }
            }
        }
    }

    // Shows its label only if the bar has room for all of them.
    component BarButton: ActionButton {
        id: button

        property string label
        readonly property real fullWidth: visible ? metrics.advanceWidth + 16 + Theme.gap + 28 : 0

        showsHint: false
        quiet: true
        text: bar.roomy ? label : ""
        hint: text ? "" : label

        TextMetrics {
            id: metrics
            font.family: Theme.textFont
            font.pixelSize: Theme.bodyText
            font.weight: button.primary ? Font.DemiBold : Font.Normal
            text: button.label
        }
    }
}
