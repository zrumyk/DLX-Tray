pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The translation of a selected text, above other apps and beside the pointer.
Window {
    id: root

    required property var controller
    // Places, moves and resizes the window.
    required property var frame
    // Windows 11 cuts the corners.
    property bool rounded: false
    readonly property int mostHeight: 420
    readonly property real wantedHeight: Math.min(mostHeight, body.implicitHeight)
    property Item resting: closeButton
    readonly property string detected: controller.detected_name && !controller.is_redirected ? qsTr("Detected: %1").arg(controller.detected_name) : ""
    onWantedHeightChanged: if (visible) frame.fit()

    width: 460
    height: 160
    // The buttons of every state fit in both languages.
    minimumWidth: 420
    minimumHeight: 110
    title: qsTr("Selection translation")
    color: Theme.surface
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
    // The owner hides the window when the translation has stopped.
    onClosing: close => {
        close.accepted = false;
        controller.close();
    }

    Shortcut {
        sequences: [StandardKey.Cancel]
        onActivated: root.controller.close()
    }
    Connections {
        target: root.controller

        function onAnnounced(message: string): void {
            body.Accessible.announce(message);
        }
        function onRestarted(): void {
            // The button or the text with the focus goes away.
            if (!languages.activeFocus) {
                // No button, which a second press of the key would use.
                body.forceActiveFocus();
                root.resting = body;
            }
        }
    }
    ColumnLayout {
        id: body
        anchors.fill: parent
        spacing: 0
        Accessible.role: Accessible.Dialog
        Accessible.name: root.title

        Item {
            Layout.fillWidth: true
            implicitHeight: head.implicitHeight + Theme.gap

            DragHandler {
                target: null
                onActiveChanged: if (active) root.frame.move()
            }
            RowLayout {
                id: head
                x: Theme.gap
                y: Theme.gap
                width: parent.width - 2 * x
                spacing: Theme.gap

                LanguageHeading {
                    id: languages
                    objectName: "selection_target"
                    // The list is higher than this window.
                    popup.popupType: Popup.Window
                    popup.objectName: "selection_languages"
                    popup.onAboutToShow: {
                        const place = root.frame.place_list(mapToItem(null, 0, 0).y, height);
                        listTop = place.x;
                        mostListHeight = place.y;
                    }
                    label: qsTr("Target language")
                    model: root.controller.languages
                    code: root.controller.target_code
                    most: root.width * 0.6
                    onChosen: code => root.controller.choose_language(code)
                }
                // Only while the popup has a language of its own, so it also shows that.
                ActionButton {
                    objectName: "selection_follow"
                    visible: root.controller.has_own_language
                    quiet: true
                    implicitWidth: 34
                    horizontalPadding: 9
                    glyph: "\uE7A7"
                    glyphColor: Theme.accent
                    hint: qsTr("Back to the language of the Text page: %1").arg(root.controller.page_language_name)
                    onClicked: {
                        // The button goes away, so the focus waits elsewhere for the translation.
                        body.forceActiveFocus();
                        root.resting = body;
                        root.controller.follow_page();
                        if (pane.visible)
                            pane.takeFocus();
                    }
                }
                ThemedText {
                    id: source
                    objectName: "selection_source"
                    Layout.fillWidth: true
                    // Without the room for it the line below takes it.
                    readonly property bool fits: Math.ceil(sentence.advanceWidth) < width

                    text: fits ? root.detected : ""
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text

                    TextMetrics {
                        id: sentence
                        font: source.font
                        text: root.detected
                    }
                }
                StarButton {
                    objectName: "selection_star"
                    visible: !root.controller.has_failed
                    enabled: root.controller.can_star
                    bare: true
                    quiet: true
                    implicitWidth: 34
                    horizontalPadding: 9
                    saved: root.controller.is_starred
                    onClicked: root.controller.toggle_star()
                }
                ActionButton {
                    id: closeButton
                    objectName: "selection_close"
                    quiet: true
                    implicitWidth: 34
                    hint: qsTr("Close")
                    focus: true
                    onClicked: root.controller.close()

                    Icon {
                        anchors.centerIn: parent
                        size: 11
                        text: "\uE8BB"
                    }
                }
            }
        }
        ThemedText {
            objectName: "selection_source_below"
            visible: root.detected && !source.fits
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapLarge
            Layout.rightMargin: Theme.gapLarge
            text: root.detected
            color: Theme.muted
            font.pixelSize: Theme.noteText
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        RowLayout {
            visible: root.controller.is_redirected
            Layout.leftMargin: Theme.gapLarge
            Layout.rightMargin: Theme.gapLarge
            spacing: Theme.gap

            Icon {
                size: 13
                text: "\uE946"
                color: Theme.muted
            }
            ThemedText {
                objectName: "selection_redirected"
                Layout.fillWidth: true
                text: qsTr("The text is already in the target language, so it goes to your second one.")
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
        }
        RowLayout {
            visible: root.controller.tone === "problem"
            Layout.margins: Theme.gapLarge
            Layout.topMargin: Theme.gap
            Layout.bottomMargin: Theme.gap
            spacing: Theme.gap

            Icon {
                Layout.alignment: Qt.AlignTop
                size: 18
                text: "\uE7BA"
                color: Theme.warn
            }
            ThemedText {
                objectName: "selection_problem"
                Layout.fillWidth: true
                text: root.controller.message
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
        }
        ColumnLayout {
            visible: root.controller.tone === "wait"
            Layout.fillWidth: true
            Layout.margins: Theme.gapLarge
            Layout.topMargin: Theme.gap
            spacing: Theme.gapMedium

            ThemedText {
                objectName: "selection_status"
                Layout.fillWidth: true
                text: root.controller.message
                color: Theme.muted
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ProgressLine {
                Layout.fillWidth: true
                visible: root.controller.is_running
                // A selection is one request, so nothing can be counted.
                operations: ({
                        value: 0,
                        maximum: 0
                    })
            }
        }
        TextPane {
            id: pane
            objectName: "selection_pane"
            visible: root.controller.can_copy
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 40
            Layout.preferredHeight: textHeight
            label: qsTr("Translation")
            placeholder: ""
            editorName: "selection_text"
            upperMargin: Theme.gap
            readOnly: true
            // Only from the place where the focus waits for it.
            onVisibleChanged: if (visible && root.resting.focus) takeFocus()
        }
        Item {
            visible: !pane.visible
            Layout.fillHeight: true
        }
        TermHint {
            hint: root.controller.term_hint
            prefix: "selection_"
            visibleRows: 2
            Layout.fillWidth: true
            Layout.leftMargin: Theme.gapMedium
            Layout.rightMargin: Theme.gapMedium
        }
        // Why the translation was not inserted.
        RowLayout {
            visible: root.controller.insert_problem
            Layout.leftMargin: Theme.gapLarge
            Layout.rightMargin: Theme.gapLarge
            Layout.bottomMargin: Theme.gapSmall
            spacing: Theme.gap

            Icon {
                Layout.alignment: Qt.AlignTop
                size: 14
                text: "\uE7BA"
                color: Theme.warn
            }
            ThemedText {
                objectName: "selection_insert_problem"
                Layout.fillWidth: true
                text: root.controller.insert_problem
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
        }
        // On the left where the text can go on, on the right what to do with the translation.
        // Two rows take what does not fit into one.
        GridLayout {
            readonly property real room: root.width - 2 * Theme.gapMedium

            Layout.fillWidth: true
            Layout.margins: Theme.gapMedium
            Layout.topMargin: Theme.gapSmall
            columns: openers.whole + columnSpacing + actions.implicitWidth <= room ? 2 : 1
            rowSpacing: Theme.gapSmall
            columnSpacing: Theme.gap

            Flow {
                id: openers

                readonly property real whole: [openText, ai].filter(button => button.visible).reduce((sum, button) => sum + button.width + spacing, -spacing)

                visible: openText.visible || ai.visible
                Layout.preferredWidth: Math.min(whole, parent.room)
                spacing: Theme.gapSmall

                ActionButton {
                    id: openText
                    objectName: "selection_open_text"
                    visible: !root.controller.has_failed
                    enabled: root.controller.can_open_in_text
                    quiet: true
                    text: qsTr("Open in Text")
                    onClicked: root.controller.open_in_text()
                }
                ActionButton {
                    id: ai
                    objectName: "selection_ai"
                    visible: root.controller.offers_ai
                    enabled: root.controller.can_open_in_ai
                    leadsToAi: true
                    quiet: true
                    text: qsTr("Open in AI")
                    onClicked: root.controller.open_in_ai()
                }
            }
            RowLayout {
                id: actions
                Layout.fillWidth: true
                spacing: Theme.gap

                Item {
                    Layout.fillWidth: true
                }
                ActionButton {
                    objectName: "selection_retry"
                    visible: root.controller.has_failed
                    enabled: root.controller.can_retry
                    primary: true
                    text: qsTr("Try again")
                    onClicked: root.controller.retry()
                }
                ActionButton {
                    objectName: "selection_insert"
                    visible: !root.controller.has_failed
                    enabled: root.controller.can_insert
                    text: qsTr("Insert")
                    hint: qsTr("Replace the selected text with the translation, without formatting")
                    onClicked: root.controller.insert()
                }
                CopyButton {
                    objectName: "selection_copy"
                    visible: !root.controller.has_failed || root.controller.can_copy
                    enabled: root.controller.can_copy
                    primary: !root.controller.has_failed
                    onCopyRequested: root.controller.copy()
                }
            }
        }
    }
    Rectangle {
        anchors.fill: parent
        color: "transparent"
        radius: root.rounded ? 8 : 0
        border.color: Theme.control
    }

    // The edges, which a window without the frame of Windows does not have.
    component Edge: MouseArea {
        required property int edges
        acceptedButtons: Qt.LeftButton
        onPressed: root.frame.resize(edges)
    }
    Edge {
        width: 5
        height: parent.height
        edges: Qt.LeftEdge
        cursorShape: Qt.SizeHorCursor
    }
    Edge {
        anchors.right: parent.right
        width: 5
        height: parent.height
        edges: Qt.RightEdge
        cursorShape: Qt.SizeHorCursor
    }
    Edge {
        width: parent.width
        height: 5
        edges: Qt.TopEdge
        cursorShape: Qt.SizeVerCursor
    }
    Edge {
        anchors.bottom: parent.bottom
        width: parent.width
        height: 5
        edges: Qt.BottomEdge
        cursorShape: Qt.SizeVerCursor
    }
    Edge {
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        width: 12
        height: 12
        edges: Qt.RightEdge | Qt.BottomEdge
        cursorShape: Qt.SizeFDiagCursor
    }
}
