pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Dialogs
import QtQuick.Layouts

// The picture has the whole page. Its text appears beside it only when the user asks for it.
Item {
    id: page

    required property var shell
    // Whether a file is held over the window.
    property bool dropping: false
    readonly property var images: shell.images_page
    readonly property var translation: shell.image_translation
    readonly property bool empty: images.stage === "empty"
    readonly property bool reading: images.stage === "reading"
    readonly property bool working: reading || translation.stage === "translating"
    readonly property bool finished: translation.stage === "done"
    readonly property bool hasText: images.stage === "text" && !images.needs_reading
    readonly property bool canTranslate: shell.translation_controller.can_start && !working && !asksLanguage && (images.needs_reading || images.has_text)
    // What the user changed after the translation.
    readonly property string outdated: translation.outdated || (finished && shell.image_term_changes.differs ? "terms" : finished && shell.image_made_differently ? "choices" : "")
    // Whether this page translates with AI.
    readonly property bool ai: shell.ai_tools.ai_pages.includes("images")
    readonly property bool asksAi: translation.stage === "translating" && shell.ai_work.page === "images"
    // Before the text is read nobody knows what it costs.
    readonly property string price: !ai ? "" : shell.ai_prices.price || (shell.ai_prices.can_cost ? qsTr("The price is known after the text is read.") : "")
    // The question about the language has its own buttons to go on.
    readonly property bool asksLanguage: images.doubt.code !== undefined
    property bool textWanted: false
    readonly property bool textShown: textWanted && images.stage === "text"
    readonly property bool narrow: width < 760
    readonly property real neededHeight: 340

    signal glossariesRequested

    function takeFocus(): void {
        if (asksLanguage)
            (doubt.item as LanguageDoubt).takeFocus();
        else if (empty)
            capture.forceActiveFocus(Qt.OtherFocusReason);
        else if (problem.shown)
            problem.takeFocus();
        else if (textShown)
            pane.takeFocus();
        else if (asksAi)
            aiProgress.takeFocus();
        else if (working)
            cancel.forceActiveFocus(Qt.OtherFocusReason);
        else if (finished && save.enabled)
            save.forceActiveFocus(Qt.OtherFocusReason);
        else if (translate.enabled)
            translate.forceActiveFocus(Qt.OtherFocusReason);
        else
            // The service can still be starting.
            readButton.forceActiveFocus(Qt.OtherFocusReason);
    }
    // The next step back: the open list, the text, the running work, the translation, then the image.
    function stepBack(): void {
        const terms = hint.item as TermHint;
        if (terms?.open)
            terms.open = false;
        else if (textShown)
            textWanted = false;
        else if (reading)
            images.stop_reading();
        else if (translation.stage)
            translation.back();
        else
            images.close();
    }
    function toggleText(): void {
        if (images.needs_reading) {
            images.read_text();
        } else {
            textWanted = !textWanted;
            if (textWanted)
                pane.takeFocus();
        }
    }
    function saveImage(): void {
        saveDialog.nameFilters = shell.image_filters();
        saveDialog.selectedFile = shell.suggested_image_url();
        saveDialog.selectedNameFilter.index = 0;
        // Windows changes it, and the extension of the name, together with the filter.
        saveDialog.defaultSuffix = saveDialog.selectedFile.toString().split(".").pop();
        saveDialog.open();
    }

    // For a text on a background that cannot be painted over.
    readonly property color labelBackground: Theme.surface
    readonly property color labelInk: Theme.ink
    onLabelBackgroundChanged: translation.set_label_colours(labelBackground, labelInk)
    onLabelInkChanged: translation.set_label_colours(labelBackground, labelInk)
    Component.onCompleted: translation.set_label_colours(labelBackground, labelInk)

    Connections {
        target: page.translation
        function onStage_changed(): void {
            if (page.finished) {
                resultPane.showStart();
                page.Accessible.announce(qsTr("Translation complete.") + (page.translation.note ? " " + page.translation.note : ""));
            }
            if (page.visible)
                Qt.callLater(page.takeFocus);
        }
    }
    Connections {
        target: page.images
        function onStage_changed(): void {
            if (page.images.stage === "text")
                pane.showStart();
            else if (["empty", "loading"].includes(page.images.stage))
                page.textWanted = false;
            // The control that had the focus can be gone.
            if (page.visible)
                Qt.callLater(page.takeFocus);
        }
        function onText_wanted(): void {
            page.textWanted = true;
            if (page.visible) {
                pane.takeFocus();
                page.Accessible.announce(qsTr("Text recognised."));
            }
        }
        function onDoubt_raised(): void {
            if (page.visible) {
                (doubt.item as LanguageDoubt).announce();
                Qt.callLater(page.takeFocus);
            }
        }
        function onNotice_changed(): void {
            const notice = page.images.notice;
            if (page.visible && notice.title !== undefined)
                page.Accessible.announce(`${notice.title}. ${notice.text}`, Accessible.Assertive);
        }
    }
    FileDialog {
        id: openDialog
        objectName: "image_dialog"
        title: qsTr("Open image")
        nameFilters: [qsTr("Images (*.png *.jpg *.jpeg *.bmp)")]
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        onAccepted: page.shell.open_images([selectedFile])
    }
    FileDialog {
        id: saveDialog
        objectName: "image_save_dialog"
        fileMode: FileDialog.SaveFile
        title: qsTr("Save the translated image")
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        onAccepted: page.shell.save_image(selectedFile, selectedNameFilter.index)
    }
    component PageShortcut: Shortcut {
        property bool possible: true

        enabled: possible && page.visible && !page.shell.dialog_open
    }
    PageShortcut {
        sequences: [StandardKey.Open]
        onActivated: openDialog.open()
    }
    // A focused editor handles the key itself.
    PageShortcut {
        sequences: [StandardKey.Paste]
        onActivated: page.shell.paste_image()
    }
    PageShortcut {
        sequences: [StandardKey.Save]
        possible: page.finished && save.enabled
        onActivated: page.saveImage()
    }
    PageShortcut {
        sequences: [StandardKey.Cancel]
        possible: !page.empty
        onActivated: page.stepBack()
    }
    PageShortcut {
        sequences: ["Ctrl+Return", "Ctrl+Enter"]
        autoRepeat: false
        possible: translate.visible && page.canTranslate && !page.empty
        onActivated: page.shell.translate_image()
    }
    PageShortcut {
        sequences: [StandardKey.ZoomIn, "Ctrl+="]
        possible: !page.empty
        onActivated: view.step(1.25)
    }
    PageShortcut {
        sequences: [StandardKey.ZoomOut]
        possible: !page.empty
        onActivated: view.step(0.8)
    }
    PageShortcut {
        sequences: ["Ctrl+0"]
        possible: !page.empty
        onActivated: view.showAll()
    }

    Rectangle {
        anchors.fill: parent
        radius: Theme.panelRadius
        color: page.finished ? Theme.result : Theme.surface
        border.width: (page.finished || page.ai) && !Theme.contrast ? 0 : 1
        border.color: Theme.line

        AiTint {
            shown: page.ai
        }
        AiHem {
            shown: page.ai && !page.asksAi && !problem.shown
            paid: page.translation.cost.paid === true
        }

        Row {
            id: languages
            x: Theme.gap
            y: 8
            readonly property real most: parent.width - tools.width - 46

            LanguageHeading {
                id: sourceLanguage
                objectName: "image_languages"
                // The target goes first when there is little room.
                most: Math.max(110, languages.most - targetLanguage.wanted - swap.width)
                label: qsTr("Language of the text in the image")
                model: page.images.languages
                code: page.images.language_code
                enabled: page.translation.stage !== "translating"
                detected: page.translation.detected_name
                onChosen: code => page.images.choose_language(code)
            }
            HintArea {
                hint: swap.hint

                SwapButton {
                    id: swap
                    objectName: "image_swap"
                    enabled: page.translation.can_swap
                    hint: enabled ? qsTr("Swap the languages. Nothing is sent.") : qsTr("Read the text to detect its language, or choose it to swap.")
                    onClicked: page.translation.swap()
                }
            }
            LanguageHeading {
                id: targetLanguage
                objectName: "image_target"
                most: languages.most - sourceLanguage.width - swap.width
                label: qsTr("Target language")
                model: page.shell.target_languages
                code: page.shell.translation_controller.target_code
                enabled: page.shell.translation_controller.can_choose_languages && !page.working
                onChosen: code => page.shell.translation_controller.choose_target(code)
            }
        }
        Row {
            id: tools
            anchors.right: parent.right
            anchors.rightMargin: 14
            y: 10
            readonly property bool roomy: page.width >= 1040

            GlossaryButton {
                id: glossaryButton
                objectName: "glossary_button"
                glossaries: page.shell.glossary_panel
                collapsed: page.width < 860
                onClicked: glossaryPanel.visible ? glossaryPanel.close() : glossaryPanel.open()

                GlossaryPanel {
                    id: glossaryPanel
                    objectName: "glossary_panel"
                    x: glossaryButton.width - width
                    y: glossaryButton.height + 6
                    glossaries: page.shell.glossary_panel
                    onAllRequested: page.glossariesRequested()
                }
            }
            Item {
                width: 6
                height: 1
            }
            ActionButton {
                objectName: "image_capture_again"
                visible: !page.empty
                quiet: true
                glyph: "\uE7A8"
                text: tools.roomy ? qsTr("New capture") : ""
                hint: tools.roomy ? "" : qsTr("New capture")
                onClicked: page.shell.capture_screen()
            }
            ActionButton {
                objectName: "image_open_another"
                visible: !page.empty
                quiet: true
                glyph: "\uE8E5"
                text: tools.roomy ? qsTr("Open…") : ""
                hint: tools.roomy ? "" : qsTr("Open…")
                onClicked: openDialog.open()
            }
            ActionButton {
                objectName: "image_close"
                visible: !page.empty
                quiet: true
                glyph: "\uE711"
                glyphColor: Theme.muted
                hint: qsTr("Close the image")
                onClicked: page.images.close()
            }
        }
        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 14
            anchors.topMargin: Theme.sheetHead
            spacing: Theme.gap

            WarningNote {
                objectName: "image_notice"
                Layout.fillWidth: true
                visible: title
                title: page.images.notice.title ?? ""
                text: page.images.notice.text ?? ""
            }
            Loader {
                id: doubt
                Layout.fillWidth: true
                active: page.asksLanguage
                visible: active
                sourceComponent: LanguageDoubt {
                    images: page.images
                }
            }
            Rectangle {
                visible: page.empty
                Layout.fillWidth: true
                Layout.fillHeight: true
                radius: 10
                color: page.dropping ? Theme.accentSoft : Theme.sunken
                border.width: page.dropping ? 2 : 1
                border.color: page.dropping ? Theme.accent : Theme.control

                ColumnLayout {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 2 * Theme.gapHuge, 520)
                    spacing: Theme.gapMedium

                    Icon {
                        Layout.alignment: Qt.AlignHCenter
                        text: "\uEB9F"
                        size: 34
                        color: Theme.accent
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        text: page.dropping ? qsTr("Drop the image to open it") : qsTr("Translate the text in an image")
                        font.family: Theme.displayFont
                        font.pixelSize: 20
                        font.weight: Font.DemiBold
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        text: qsTr("Capture an area of the screen, drop a PNG, JPG or BMP file here, or paste an image: Ctrl+V.")
                        color: Theme.muted
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                    }
                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter
                        spacing: Theme.gap

                        ActionButton {
                            id: capture
                            objectName: "image_capture"
                            primary: true
                            glyph: "\uE7A8"
                            text: qsTr("Capture the screen")
                            onClicked: page.shell.capture_screen()
                        }
                        ActionButton {
                            objectName: "image_open"
                            glyph: "\uE8E5"
                            text: qsTr("Open file…")
                            onClicked: openDialog.open()
                        }
                    }
                    ThemedText {
                        objectName: "image_privacy"
                        Layout.fillWidth: true
                        text: (page.images.shortcut ? qsTr("Capture from any app: %1.").arg(page.images.shortcut) + " " : "") + qsTr("The image never leaves this computer. Only its text is sent, when you press Translate.")
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                    }
                }
            }
            RowLayout {
                visible: !page.empty
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: Theme.sheetGap

                Rectangle {
                    visible: !page.textShown || !page.narrow
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    radius: 10
                    color: Theme.sunken
                    border.width: Theme.contrast ? 1 : 0
                    border.color: Theme.line

                    PictureView {
                        id: view
                        objectName: "image_area"
                        anchors.fill: parent
                        anchors.margins: 1
                        source: page.translation.picture || page.images.picture
                        largeSource: page.translation.picture ? page.translation.large_picture : page.images.large_picture
                        pixels: page.images.picture_size
                        description: page.translation.picture ? qsTr("The image with the translation") : qsTr("The original image")
                    }
                    ProgressLine {
                        objectName: "image_progress"
                        visible: page.working && !page.asksAi
                        width: parent.width
                        operations: page.shell.operations_controller
                        label: page.reading ? qsTr("Reading the text…") : qsTr("Translation progress")
                        // The reading has no steps, and the operation can be the one of another page.
                        indeterminate: page.reading || operations.maximum === 0
                    }
                    // The waves need a ground of their own, because a picture can have any colour.
                    Rectangle {
                        visible: page.asksAi && !Theme.contrast
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: 18
                        color: Theme.surface

                        AiWaves {
                            objectName: "image_waves"
                            anchors.fill: parent
                            anchors.margins: 3
                            moving: !problem.shown
                            flat: problem.shown
                            paid: page.shell.ai_work.paid
                        }
                    }
                    ActionButton {
                        objectName: "image_original"
                        visible: page.finished && page.translation.has_picture
                        anchors.left: parent.left
                        anchors.bottom: parent.bottom
                        anchors.margins: 10
                        glyph: "\uE7B3"
                        text: parent.width < 460 ? "" : label
                        hint: text ? "" : label
                        readonly property string label: page.translation.original ? qsTr("Show translation") : qsTr("Show original")
                        onClicked: page.translation.show_original()
                    }
                    Rectangle {
                        visible: view.source && !page.asksAi
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.margins: 10
                        width: zoom.width + 4
                        height: Theme.controlHeight
                        radius: Theme.radius
                        color: Theme.surface
                        border.color: Theme.control

                        Row {
                            id: zoom
                            x: 2

                            ActionButton {
                                objectName: "zoom_out"
                                quiet: true
                                glyph: "\uE71F"
                                enabled: view.canShrink
                                hint: qsTr("Smaller (Ctrl+-)")
                                onClicked: view.step(0.8)
                            }
                            ThemedText {
                                objectName: "zoom_percent"
                                width: 52
                                height: Theme.controlHeight
                                text: qsTr("%1%").arg(view.percent)
                                horizontalAlignment: Text.AlignHCenter
                                font.pixelSize: Theme.noteText
                                Accessible.role: Accessible.StaticText
                                Accessible.name: qsTr("Size of the image: %1%").arg(view.percent)
                            }
                            ActionButton {
                                objectName: "zoom_in"
                                quiet: true
                                glyph: "\uE8A3"
                                enabled: view.canGrow
                                hint: qsTr("Larger (Ctrl++)")
                                onClicked: view.step(1.25)
                            }
                            ActionButton {
                                objectName: "zoom_all"
                                quiet: true
                                glyph: "\uE9A6"
                                enabled: !view.fitted
                                hint: qsTr("Show the whole image (Ctrl+0)")
                                onClicked: view.showAll()
                            }
                        }
                    }
                }
                Rectangle {
                    id: textPanel
                    objectName: "image_text_panel"
                    readonly property var notes: page.finished && (!page.ai || page.shell.ai_tools.include_notes) ? page.translation.notes : []
                    // A low panel has no room for both texts and the notes, so a button brings them.
                    readonly property bool low: height < 440
                    property bool notesWanted: false
                    readonly property bool onlyNotes: low && notesWanted && notes.length > 0

                    visible: page.textShown
                    Layout.fillWidth: page.narrow
                    Layout.preferredWidth: page.narrow ? -1 : Math.min(400, page.width * 0.4)
                    Layout.fillHeight: true
                    radius: 10
                    color: Theme.surface
                    border.color: Theme.line

                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 1
                        spacing: 0

                        RowLayout {
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.gapLarge
                            Layout.rightMargin: 6
                            Layout.topMargin: 6

                            ElidedText {
                                Layout.fillWidth: true
                                text: qsTr("Recognised text")
                                font.weight: Font.DemiBold
                                Accessible.ignored: true
                            }
                            ActionButton {
                                objectName: "image_hide_text"
                                quiet: true
                                glyph: "\uE711"
                                glyphColor: Theme.muted
                                hint: qsTr("Hide text")
                                onClicked: {
                                    page.textWanted = false;
                                    page.takeFocus();
                                }
                            }
                        }
                        TextPane {
                            id: pane
                            objectName: "image_pane"
                            visible: !textPanel.onlyNotes
                            // The text on its way must stay the one that was sent.
                            locked: page.translation.stage === "translating"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            textSize: Theme.previewText
                            label: qsTr("Recognised text")
                            placeholder: qsTr("The text is empty.")
                            editorName: "image_text"
                            paste: () => page.shell.paste_only_image()
                            finishInput: () => page.shell.finish_input()
                        }
                        ThemedText {
                            visible: !textPanel.onlyNotes
                            Layout.fillWidth: true
                            Layout.leftMargin: Theme.gapLarge
                            Layout.rightMargin: Theme.gapLarge
                            Layout.bottomMargin: Theme.gap
                            text: qsTr("You can correct a mistake here and translate again.")
                            wrapMode: Text.Wrap
                            color: Theme.muted
                            font.pixelSize: Theme.noteText
                            Accessible.role: Accessible.StaticText
                            Accessible.name: text
                        }
                        Rectangle {
                            visible: page.finished && !textPanel.onlyNotes
                            Layout.fillWidth: true
                            implicitHeight: 1
                            color: Theme.line
                        }
                        ThemedText {
                            visible: page.finished && !textPanel.onlyNotes
                            Layout.leftMargin: Theme.gapLarge
                            Layout.topMargin: Theme.gapMedium
                            text: qsTr("Translation: %1").arg(page.translation.target_name)
                            font.weight: Font.DemiBold
                            Accessible.ignored: true
                        }
                        TextPane {
                            id: resultPane
                            objectName: "image_result_pane"
                            visible: page.finished && !textPanel.onlyNotes
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            textSize: Theme.previewText
                            label: qsTr("Translation")
                            placeholder: ""
                            editorName: "image_result_text"
                            readOnly: true
                        }
                        NotesPanel {
                            visible: notes.length > 0 && (!textPanel.low || textPanel.onlyNotes)
                            Layout.fillWidth: true
                            Layout.fillHeight: textPanel.onlyNotes
                            Layout.preferredHeight: 124
                            prefix: "image_"
                            inner: true
                            beside: false
                            ofFile: true
                            notes: textPanel.notes
                        }
                        RowLayout {
                            visible: page.finished
                            Layout.alignment: Qt.AlignRight
                            Layout.margins: 10
                            Layout.topMargin: Theme.gapSmall
                            spacing: Theme.gap

                            ActionButton {
                                objectName: "image_notes"
                                visible: textPanel.low && textPanel.notes.length > 0
                                quiet: true
                                current: textPanel.onlyNotes
                                glyph: "\uE70B"
                                glyphColor: Theme.ai
                                text: qsTr("Notes: %1").arg(textPanel.notes.length)
                                onClicked: textPanel.notesWanted = !textPanel.notesWanted
                            }
                            ActionButton {
                                objectName: "image_open_text"
                                visible: page.finished
                                enabled: page.shell.translation_controller.can_start
                                glyph: "\uE8D2"
                                text: qsTr("Open in “Text”")
                                hint: qsTr("Open the text and the translation on the Text page")
                                onClicked: page.shell.open_image_text()
                            }
                        }
                    }
                }
            }
            Loader {
                id: hint
                active: page.finished && page.translation.term_hint.text && !page.outdated
                visible: active
                Layout.fillWidth: true
                sourceComponent: TermHint {
                    color: Theme.surface
                    hint: page.translation.term_hint
                    prefix: "image_"
                    visibleRows: page.height < 480 ? 2 : 4
                }
            }
            AiProblem {
                id: problem
                objectName: "image_ai_problem"
                visible: shown
                Layout.fillWidth: true
                shell: page.shell
                place: "images"
                onAnswered: goesOn => {
                    if (goesOn)
                        aiProgress.takeFocus();
                    else
                        // The card is still there, and a translation can begin meanwhile.
                        Qt.callLater(page.takeFocus);
                }
            }
            AiProgress {
                id: aiProgress
                visible: page.asksAi
                Layout.fillWidth: true
                Layout.topMargin: 14 - Theme.gap
                work: page.shell.ai_work
                operations: page.shell.operations_controller
                remark: problem.shown ? "" : qsTr("AI gets only the text, not the image.")
            }
            RowLayout {
                visible: !page.empty && !page.asksAi
                Layout.fillWidth: true
                Layout.topMargin: 14 - Theme.gap
                spacing: Theme.gap

                readonly property bool warns: !page.working && !page.outdated && (page.images.doubtful || page.finished && page.translation.note)

                Icon {
                    visible: note.text
                    size: 14
                    text: page.working ? "\uE895" : parent.warns ? "\uE7BA" : page.outdated === "terms" ? "\uE82D" : page.outdated === "choices" ? "\uE8D2" : page.outdated === "text" ? "\uE70F" : page.outdated ? "\uE774" : "\uE946"
                    color: parent.warns ? Theme.warn : Theme.accent
                }
                ThemedText {
                    id: note
                    objectName: "image_state"
                    Layout.fillWidth: true
                    // The buttons keep their width.
                    Layout.preferredWidth: 1
                    text: {
                        if (page.reading)
                            return qsTr("Reading the text…");
                        if (page.translation.stage === "translating")
                            return page.shell.operations_controller.text || qsTr("Translating…");
                        if (page.outdated === "language")
                            return qsTr("Another language is chosen. This is the last translation.");
                        if (page.outdated === "text")
                            return qsTr("The text was corrected. This is the last translation.");
                        if (page.outdated === "terms")
                            return qsTr("Translated with other terms.");
                        if (page.outdated === "choices")
                            return page.shell.image_made_differently;
                        const doubt = page.images.doubtful ? qsTr("The text is uncertain. Compare it with the image.") : "";
                        if (page.finished && page.translation.note)
                            return [page.translation.note, doubt].filter(Boolean).join(" ");
                        if (!page.finished && !page.shell.translation_controller.can_start && page.shell.translation_controller.unavailable_text)
                            return page.shell.translation_controller.unavailable_text;
                        const price = page.finished ? "" : page.price;
                        if (doubt)
                            return [doubt, page.finished || !page.images.is_automatic ? "" : qsTr("If it is in another language, choose it above."), price].filter(Boolean).join(" ");
                        return price;
                    }
                    wrapMode: Text.Wrap
                    maximumLineCount: 3
                    elide: Text.ElideRight
                    color: parent.warns ? Theme.ink : Theme.muted
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
                AiCost {
                    objectName: "image_ai_cost"
                    cost: page.translation.cost
                    brief: page.narrow
                }
                ActionButton {
                    id: cancel
                    objectName: "image_cancel"
                    visible: page.working
                    raised: true
                    text: qsTr("Cancel")
                    onClicked: page.reading ? page.images.stop_reading() : page.translation.back()
                }
                ActionButton {
                    id: readButton
                    objectName: "image_text_button"
                    visible: !page.working && (page.images.needs_reading || page.images.stage === "text")
                    raised: true
                    quiet: page.finished
                    glyph: "\uE8D2"
                    readonly property string label: page.images.needs_reading ? qsTr("Read the text") : page.textShown ? qsTr("Hide text") : qsTr("Show text")
                    text: page.finished && page.narrow ? "" : label
                    hint: text ? "" : label
                    onClicked: page.toggleText()
                }
                CopyButton {
                    objectName: "image_copy"
                    visible: page.finished && !page.working
                    raised: true
                    quiet: true
                    label: qsTr("Copy text")
                    bare: page.width < 860
                    onCopyRequested: page.translation.copy()
                }
                HintArea {
                    visible: page.finished && !page.working
                    hint: page.translation.has_picture ? "" : page.translation.note

                    ActionButton {
                        id: save
                        objectName: "image_save"
                        primary: !page.outdated
                        ai: page.ai
                        quiet: page.outdated
                        raised: true
                        enabled: page.translation.has_picture && !page.translation.is_saving
                        glyph: "\uE74E"
                        text: page.outdated && page.narrow ? "" : qsTr("Save…")
                        hint: qsTr("Save the translated image (Ctrl+S)")
                        onClicked: page.saveImage()
                    }
                }
                HintArea {
                    visible: !page.working && (!page.finished || page.outdated)
                    hint: page.shell.translation_controller.unavailable_text

                    ActionButton {
                        id: translate
                        objectName: "image_translate"
                        primary: true
                        ai: page.ai
                        enabled: page.canTranslate
                        text: qsTr("Translate")
                        hint: page.shell.translation_controller.unavailable_text || qsTr("Translate (Ctrl+Enter)")
                        onClicked: page.shell.translate_image()
                    }
                }
            }
        }
    }
}
