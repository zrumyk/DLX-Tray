pragma ComponentBehavior: Bound
import QtQuick

// The pages in the row of the window buttons. The free part between them moves the window.
Rectangle {
    id: bar

    required property var shell
    required property int page
    readonly property var updates: shell.update_controller
    readonly property var tools: shell.ai_tools
    // The window button under the pointer, which Windows does not pass on.
    property string pointed
    // The room of an update always counts, so nothing moves when one appears.
    readonly property real textsWidth: pages.x + pages.fullWidth + Theme.leastFreeWidth + update.reservedWidth + side.fixedWidth
    readonly property bool narrow: width < textsWidth
    readonly property list<Item> stops: [text, files, images, history, saved, glossaries, ai, update, settings, about]
    // The entry that the Tab key reaches. The arrows lead to the others.
    readonly property Item stop: stops.find(item => item.activeFocus) ?? stops.find(item => item.checked) ?? text

    signal opened(target: int)

    implicitHeight: Theme.barHeight
    color: Window.active ? Theme.bar : Theme.barAway
    Accessible.role: Accessible.PageTabList
    Accessible.name: qsTr("Pages")

    function move(event: var): void {
        const present = stops.filter(item => item.visible && item.enabled);
        const index = present.indexOf(stop);
        const target = {
            [Qt.Key_Left]: index - 1,
            [Qt.Key_Right]: index + 1,
            [Qt.Key_Home]: 0,
            [Qt.Key_End]: present.length - 1
        }[event.key];
        if (target === undefined || event.modifiers & ~Qt.KeypadModifier) {
            event.accepted = false;
        } else if (present[target]) {
            shell.focus_frames.show();
            present[target].forceActiveFocus(Qt.TabFocusReason);
        }
    }
    function takeFocus(): void {
        (stops.find(item => item.checked) ?? text).forceActiveFocus(Qt.OtherFocusReason);
    }

    component Entry: PageEntry {
        id: entry

        property int target: -1

        collapsed: bar.narrow
        checked: target === bar.page
        focusPolicy: bar.stop === entry ? Qt.StrongFocus : Qt.ClickFocus
        onClicked: if (target >= 0) bar.opened(target)
        Keys.onPressed: event => bar.move(event)
    }

    Row {
        id: pages
        objectName: "page_entries"
        x: Theme.gap

        // Without a loop: the width of the texts does not depend on what is shown.
        readonly property real fullWidth: children.reduce((sum, item) => sum + (item.visible ? item.fullWidth : 0), 0)

        Entry {
            id: text
            objectName: "nav_text"
            target: Main.Text
            glyph: "\uE8D2"
            text: qsTr("Text")
        }
        Entry {
            id: files
            objectName: "nav_files"
            target: Main.Files
            glyph: "\uE8A5"
            text: qsTr("Files")
        }
        Entry {
            id: images
            objectName: "nav_images"
            target: Main.Images
            glyph: "\uEB9F"
            text: qsTr("Images")
        }
        Entry {
            id: history
            objectName: "nav_history"
            target: Main.History
            glyph: "\uE81C"
            text: qsTr("History")
        }
        Entry {
            id: saved
            objectName: "nav_saved"
            target: Main.Saved
            glyph: "\uE734"
            text: qsTr("Saved")
        }
        Entry {
            id: glossaries
            objectName: "nav_glossaries"
            target: Main.Glossaries
            glyph: "\uE82D"
            text: qsTr("Glossaries")
        }
        // It switches a mode and opens no page. While AI is off for everyone, only the settings name it.
        Entry {
            id: ai
            objectName: "nav_ai"
            visible: bar.tools.available
            enabled: bar.tools.can_change
            glyph: "\uE945"
            text: bar.tools.ai_mode ? qsTr("AI: on") : qsTr("AI: off")
            Accessible.role: Accessible.Button
            onClicked: bar.tools.set_ai_mode(!bar.tools.ai_mode)
        }
    }
    // The mark of the open page. It moves from one entry to the next.
    Rectangle {
        id: mark
        objectName: "page_mark"
        readonly property Item entry: bar.stops.find(item => item.checked) ?? null
        // Another width of the window moves the entries, and the mark has to stay with them.
        property bool travels: false
        readonly property real place: !entry ? 0 : entry.parent === side ? side.x + entry.x : pages.x + entry.x

        onEntryChanged: travels = Theme.animated && bar.Window.active
        visible: entry !== null
        x: place + 10
        y: parent.height - height
        width: (entry?.width ?? 20) - 20
        height: 3
        topLeftRadius: 2
        topRightRadius: 2
        color: bar.Window.active ? Theme.barMark : Theme.barAwayInk

        Behavior on x {
            enabled: mark.travels
            NumberAnimation {
                duration: Theme.medium
                easing.type: Easing.OutCubic
                onRunningChanged: if (!running) mark.travels = false
            }
        }
        Behavior on width {
            enabled: mark.travels
            NumberAnimation {
                duration: Theme.medium
                easing.type: Easing.OutCubic
            }
        }
    }
    // No positioner, which would place a new update only with the next frame.
    Item {
        id: side
        objectName: "side_entries"
        anchors.right: buttons.left
        anchors.rightMargin: 6
        width: settings.width + about.width + (update.visible ? update.width : 0)
        height: parent.height

        readonly property real fixedWidth: settings.width + about.width + anchors.rightMargin + buttons.width

        // It opens a dialog and no page.
        UpdateEntry {
            id: update
            objectName: "nav_update"
            anchors.right: settings.left
            visible: version
            version: bar.updates.available
            collapsed: bar.narrow
            focusPolicy: bar.stop === update ? Qt.StrongFocus : Qt.ClickFocus
            onClicked: bar.shell.show_update()
            Keys.onPressed: event => bar.move(event)
        }
        Entry {
            id: settings
            objectName: "nav_settings"
            anchors.right: about.left
            target: Main.Settings
            collapsed: true
            width: Theme.sideEntryWidth
            glyph: "\uE713"
            text: qsTr("Settings")
        }
        Entry {
            id: about
            objectName: "nav_about"
            anchors.right: parent.right
            target: Main.About
            collapsed: true
            width: Theme.sideEntryWidth
            glyph: "\uE946"
            text: qsTr("About")
        }
    }
    Row {
        id: buttons
        anchors.right: parent.right

        WindowButton {
            objectName: "window_minimize"
            glyph: "\uE921"
            hint: qsTr("Minimize")
            pointed: bar.pointed === objectName
            onClicked: bar.Window.window.showMinimized()
        }
        WindowButton {
            objectName: "window_maximize"
            readonly property bool maximized: bar.Window.visibility === Window.Maximized

            glyph: maximized ? "\uE923" : "\uE922"
            hint: maximized ? qsTr("Restore") : qsTr("Maximize")
            pointed: bar.pointed === objectName
            onClicked: maximized ? bar.Window.window.showNormal() : bar.Window.window.showMaximized()
        }
        WindowButton {
            objectName: "window_close"
            glyph: "\uE8BB"
            hint: qsTr("Close")
            closes: true
            pointed: bar.pointed === objectName
            onClicked: bar.Window.window.close()
        }
    }
}
