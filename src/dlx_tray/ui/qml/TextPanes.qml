pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The source and the result as two sheets. Each has its language as the heading.
Item {
    id: panes

    required property var shell
    // Whether the places of the notes are marked.
    property bool showsNotes: false
    readonly property var translation: shell.translation_controller
    // A search in the property of the shell would convert the whole list for every item.
    readonly property var sourceLanguages: shell.source_languages
    // Whether the controller works on these texts and not on those of the other page.
    property bool active: true
    readonly property var automatic: shell.automatic_translation
    // Whether this page translates with AI, also while another page is open.
    readonly property bool ai: shell.ai_tools.ai_pages.includes("text")
    // Glossary terms that the result does not have.
    readonly property var termHint: shell.text_hint
    // Whether other glossaries than those of the translation are in use now.
    readonly property bool termsDiffer: shell.term_changes.differs
    // The text needed no translation. This counts more than other terms or choices.
    readonly property bool alreadyThere: shell.second_language.is_offered
    // The part of the width that the source takes. The user can drag the border.
    property real share: 0.5
    readonly property real sourceWidth: allowedWidth((width - Theme.sheetGap) * share)
    // Also for an operation of the other page, which locks this one.
    readonly property bool working: shell.operations_controller.is_busy
    // Whether AI works on the text of this page.
    readonly property bool asksAi: working && active && shell.ai_work.page === "text"
    // An unknown code finds nothing.
    readonly property string detected: languageName(translation.detected_code)
    // While the user types, the last found language stays in the heading until the next answer.
    readonly property bool expectsAnswer: automatic.outdated && source.length > 0 && !["paused", "stopped", "too_long", "failed", "outdated"].includes(automatic.state)
    // Only from an answer to this text, also when that names no language.
    readonly property bool answered: active && translation.is_current
    property string lastDetected
    onAnsweredChanged: rememberLanguage()
    onDetectedChanged: rememberLanguage()

    function languageName(code: string): string {
        return sourceLanguages.find(item => item.code === code)?.name ?? "";
    }
    // Asks the controller itself, because only one of the two properties can have its new value yet.
    function rememberLanguage(): void {
        if (active && translation.is_current)
            lastDetected = languageName(translation.detected_code);
    }

    // Both sheets keep room for their buttons.
    function allowedWidth(wanted: real): real {
        const all = width - Theme.sheetGap;
        const least = Math.min(Theme.leastSheetWidth, all / 2);
        return Math.round(Math.max(least, Math.min(all - least, wanted)));
    }

    signal copyRequested
    signal glossariesRequested
    // The user went to another place in the source or in the result.
    signal inspected(position: int, inSource: bool)

    Connections {
        target: panes.translation
        function onResult_added(position: int): void {
            // The document tells the view about its new text first.
            if (panes.active)
                Qt.callLater(result.reveal, position);
        }
    }
    function takeFocus(): void {
        source.takeFocus();
    }
    function focusTranslate(): void {
        translate.forceActiveFocus(Qt.TabFocusReason);
    }

    Rectangle {
        id: sourceSheet
        width: panes.sourceWidth
        height: parent.height
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        LanguageHeading {
            id: sourceHeading
            objectName: "source_languages"
            x: Theme.gap
            y: 8
            most: parent.width - x - 26 - (clear.visible ? clear.width : 0)
            label: qsTr("Source language")
            model: panes.sourceLanguages
            code: panes.translation.source_code
            enabled: panes.translation.can_choose_languages
            detected: panes.detected || (panes.expectsAnswer && code === "auto" ? panes.lastDetected : "")
            onChosen: code => panes.translation.choose_source(code)
        }
        ActionButton {
            id: clear
            objectName: "clear_source"
            // The heading and the button of the next sheet stand around the seam.
            anchors.right: parent.right
            anchors.rightMargin: 22
            y: 10
            visible: source.length > 0
            enabled: panes.translation.can_choose_languages && !panes.translation.is_loading
            quiet: true
            glyph: "\uE711"
            glyphColor: Theme.muted
            hint: qsTr("Clear the text")
            onClicked: {
                panes.shell.clear_source();
                source.takeFocus();
            }
        }
        ColumnLayout {
            anchors.fill: parent
            anchors.topMargin: Theme.sheetHead
            spacing: 0

            TextPane {
                id: source
                objectName: "source_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.leftMargin: 1
                Layout.rightMargin: 1
                upperMargin: Theme.gapSmall
                editorName: "source_text"
                label: qsTr("Source text")
                placeholder: qsTr("Enter or paste a text")
                // Nothing may change while a translation or a file operation runs.
                locked: panes.translation.is_loading || !panes.translation.can_choose_languages
                insert: (start, end, text) => panes.shell.insert_text(start, end, text)
                finishInput: () => panes.shell.finish_input()
                onCursorMoved: position => panes.inspected(position, true)
                onLengthChanged: if (length === 0) panes.lastDetected = ""
                paste: (start, end) => panes.shell.paste_text(start, end)
            }
            TypingState {
                Layout.fillWidth: true
                Layout.leftMargin: Theme.gapLarge
                Layout.rightMargin: Theme.gapLarge
                Layout.topMargin: Theme.gapSmall
                objectName: "typing_state"
                // The controller counts only the text that it currently works on.
                count: panes.active && source.length > 0 ? panes.translation.counter_text : ""
                hint: qsTr("Characters are counted in UTF-16 code units.")
                // Translation while typing belongs to DLX.
                automatic: panes.ai ? null : panes.automatic
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.leftMargin: Theme.gapLarge
                Layout.topMargin: Theme.gapSmall
                spacing: Theme.gap

                // Before the click, not after it.
                AiPrice {
                    objectName: "ai_price"
                    visible: panes.ai
                    Layout.fillWidth: true
                    prices: panes.shell.ai_prices
                    brief: sourceSheet.width < 470
                }
                HintArea {
                    visible: !panes.ai
                    Layout.fillWidth: true
                    hint: panes.automatic.locked || panes.automatic.note || (panes.working ? qsTr("Wait until the current operation ends.") : "")

                    ToggleSwitch {
                        id: option
                        objectName: "translate_while_typing"
                        readonly property string hint: qsTr("After each pause in typing, the text is sent to DLX without pressing Translate.")

                        width: parent.width
                        enabled: panes.automatic.available && !panes.automatic.locked && !panes.working
                        checked: panes.automatic.enabled
                        text: qsTr("Translate while typing")
                        Accessible.description: hint
                        ToolTip.visible: hovered || visualFocus
                        ToolTip.delay: 600
                        ToolTip.text: hint
                        onToggled: {
                            panes.automatic.set_enabled(checked);
                            checked = Qt.binding(() => panes.automatic.enabled);
                        }
                    }
                }
                HintArea {
                    hint: panes.translation.unavailable_text

                    ActionButton {
                        id: translate
                        objectName: "translate"
                        primary: true
                        ai: panes.ai
                        enabled: panes.active && panes.translation.can_translate
                        text: qsTr("Translate")
                        hint: panes.translation.unavailable_text || qsTr("Translate (Ctrl+Enter)")
                        onClicked: panes.shell.translate()
                    }
                }
            }
        }
    }
    // Between the sheets, also for the Tab key.
    HintArea {
        x: panes.sourceWidth + (Theme.sheetGap - width) / 2
        y: 8
        z: 1
        hint: swap.hint

        SwapButton {
            id: swap
            objectName: "swap"
            enabled: panes.translation.can_swap
            hint: panes.translation.knows_source_language ? qsTr("Swap languages and texts") : qsTr("Translate to detect the source language, or choose it to swap.")
            onClicked: panes.translation.swap()
        }
    }
    Rectangle {
        id: resultSheet
        anchors.right: parent.right
        width: panes.width - Theme.sheetGap - panes.sourceWidth
        height: parent.height
        radius: Theme.panelRadius
        color: Theme.result
        border.width: Theme.contrast ? 1 : 0
        border.color: Theme.line

        AiTint {
            shown: panes.ai
        }

        // While the sheet is empty the waves stand in its middle. No line ever crosses a text.
        AiWaves {
            id: waves
            objectName: "ai_waves"

            readonly property bool waits: panes.asksAi && result.length === 0
            // Between the hint of the empty sheet and the words that name the key.
            readonly property real upper: Theme.sheetHead + 40
            readonly property real lower: Math.max(upper + 20, parent.height - 64)
            readonly property real place: Math.max(upper, Math.min(lower - height, parent.height * 0.46 - height / 2))
            // They rise from above those words. A new size of the window moves them at once.
            property real lift: 0

            onWaitsChanged: if (waits)
                rise.restart()

            x: 1
            y: place + lift
            width: parent.width - 2
            height: Math.min(84, lower - upper)
            // After a problem they become flat and go.
            opacity: waits && !problem.shown ? 1 : 0
            moving: waits && !problem.shown
            flat: problem.shown
            paid: panes.shell.ai_work.paid

            NumberAnimation {
                id: rise
                target: waves
                property: "lift"
                from: Math.max(0, waves.lower - waves.height - waves.place)
                to: 0
                duration: 2 * Theme.slow
                easing.type: Easing.OutCubic
            }
            Behavior on opacity {
                SequentialAnimation {
                    PauseAnimation {
                        duration: waves.flat ? Theme.slow : 0
                    }
                    NumberAnimation {
                        duration: Theme.medium
                        easing.type: Easing.OutCubic
                    }
                }
            }
        }
        AiHem {
            objectName: "ai_hem"
            shown: panes.ai && !waves.waits && !problem.shown
            moving: panes.asksAi && result.length > 0
            paid: panes.asksAi ? panes.shell.ai_work.paid : panes.shell.text_cost.paid === true
        }

        ResultHead {
            width: parent.width
            shell: panes.shell
            onGlossariesRequested: panes.glossariesRequested()
        }
        ColumnLayout {
            anchors.fill: parent
            anchors.topMargin: Theme.sheetHead
            spacing: 0

            // Where the translation would be, or below the part that is ready.
            AiProblem {
                id: problem
                objectName: "text_problem"
                visible: shown
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 14
                shell: panes.shell
                place: "text"
                onAnswered: goesOn => {
                    if (goesOn)
                        progress.takeFocus();
                    else
                        translate.forceActiveFocus(Qt.OtherFocusReason);
                }
            }
            TextPane {
                id: result
                objectName: "result_pane"
                ground: panes.ai ? Theme.aiResult : Theme.result
                Layout.fillWidth: true
                Layout.fillHeight: true
                upperMargin: Theme.gapSmall
                sideMargin: Theme.resultMargin
                editorName: "result_text"
                label: qsTr("Translation result")
                outdated: panes.automatic.outdated
                placeholder: problem.shown ? "" : qsTr("Translation")
                onCursorMoved: position => panes.inspected(position, false)
                readOnly: true
                notes: panes.showsNotes ? panes.shell.text_notes : null
            }
            Loader {
                // Most translations have no hint.
                active: panes.termHint.text && !panes.termsDiffer
                visible: active
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.topMargin: 0
                Layout.bottomMargin: 0
                sourceComponent: TermHint {
                    color: Theme.surface
                    hint: panes.termHint
                    visibleRows: panes.height < 420 ? 2 : 4
                }
            }
            // It replaces the hint, which belonged to the other terms.
            PageNote {
                objectName: "terms_differ"
                visible: panes.termsDiffer && !panes.working && !panes.alreadyThere
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 14
                glyph: "\uE82D"
                text: qsTr("Translated with other terms.")
                action: qsTr("Translate again")
                actionName: "translate_again"
                actionEnabled: panes.translation.can_translate
                onTriggered: panes.shell.translate()
            }
            PageNote {
                objectName: "text_made_differently"
                visible: panes.shell.text_made_differently && !panes.working && !panes.alreadyThere
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 14
                glyph: "\uE8D2"
                text: panes.shell.text_made_differently
                action: qsTr("Translate again")
                actionName: "translate_with_choices"
                actionEnabled: panes.translation.can_translate
                onTriggered: panes.shell.translate()
            }
            SecondNote {
                objectName: "second_note"
                visible: panes.alreadyThere && !panes.working
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 14
                second: panes.shell.second_language
                ai: panes.ai
                usable: panes.active && panes.translation.can_translate
                unavailable: panes.translation.unavailable_text
                onTriggered: {
                    // The button goes away. The focus waits where the next translation begins.
                    translate.forceActiveFocus(Qt.OtherFocusReason);
                    second.translate();
                }
            }
            // The progress takes the place of the buttons, so nothing jumps.
            ProgressRow {
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.leftMargin: Theme.resultMargin
                visible: panes.working && !panes.asksAi
                operations: panes.shell.operations_controller
            }
            AiProgress {
                id: progress
                onEnded: translate.forceActiveFocus(Qt.OtherFocusReason)
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.leftMargin: Theme.resultMargin
                visible: panes.asksAi
                work: panes.shell.ai_work
                operations: panes.shell.operations_controller
            }
            RowLayout {
                id: footer
                Layout.fillWidth: true
                Layout.margins: 14
                visible: !panes.working
                layoutDirection: Qt.RightToLeft
                spacing: tight ? 4 : Theme.gap

                // Its own width would follow the buttons.
                readonly property bool tight: resultSheet.width < 420

                CopyButton {
                    id: copy
                    objectName: "copy_result"
                    enabled: result.length > 0 && !panes.translation.is_loading
                    raised: true
                    onCopyRequested: panes.copyRequested()
                }
                StarButton {
                    id: star
                    objectName: "star"
                    bare: footer.tight || (costSign.visible && resultSheet.width < 520)
                    quiet: true
                    saved: panes.shell.is_starred
                    enabled: panes.shell.can_star
                    onClicked: panes.shell.toggle_star()
                }
                Item {
                    Layout.fillWidth: true
                }
                AiCost {
                    id: costSign
                    objectName: "ai_cost"
                    // It gives way to the buttons. The width of the row itself would follow the sign.
                    Layout.maximumWidth: Math.max(0, resultSheet.width - 28 - copy.width - star.width - 3 * footer.spacing)
                    cost: panes.shell.text_cost
                    brief: footer.tight
                }
            }
        }
    }

    PaneDivider {
        objectName: "divider"
        x: panes.sourceWidth
        width: Theme.sheetGap
        height: parent.height
        onMoved: distance => panes.share = panes.allowedWidth(panes.sourceWidth + distance) / (panes.width - Theme.sheetGap)
    }
}
