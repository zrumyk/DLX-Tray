pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// The source and the result as two sheets, for a text or a file. Each has its language as the heading.
Item {
    id: panes

    required property var shell
    readonly property var translation: shell.translation_controller
    // A search in the property of the shell would convert the whole list for every item.
    readonly property var sourceLanguages: shell.source_languages
    // Whether the controller works on these texts and not on those of the other page.
    property bool active: true
    property bool editable: true
    // False once another action is the obvious next step.
    property bool translateFirst: true
    // The translation while typing, only for a text.
    property var automatic: null
    // Whether the result can be starred.
    property bool savable: false
    // Glossary terms that the result does not have.
    property var termHint: null
    // Whether other glossaries than those of the translation are in use now.
    property var termChanges: null
    readonly property bool termsDiffer: termChanges?.differs ?? false
    // Distinguishes the object names of the two pages.
    property string prefix
    // The part of the width that the source takes. The user can drag the border.
    property real share: 0.5
    readonly property real sourceWidth: allowedWidth((width - Theme.sheetGap) * share)
    // Also for an operation of the other page, which locks this one.
    readonly property bool working: shell.operations_controller.is_busy
    // An unknown code finds nothing.
    readonly property string detected: languageName(translation.detected_code)
    // While the user types, the last found language stays in the heading until the next answer.
    readonly property bool expectsAnswer: automatic !== null && automatic.outdated && source.length > 0 && !["paused", "stopped", "too_long", "failed", "outdated"].includes(automatic.state)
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
            visible: panes.editable && source.length > 0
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
                objectName: panes.prefix + "source_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.leftMargin: 1
                Layout.rightMargin: 1
                upperMargin: Theme.gapSmall
                editorName: panes.prefix + "source_text"
                label: qsTr("Source text")
                placeholder: panes.editable ? qsTr("Enter or paste a text") : ""
                readOnly: !panes.editable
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
                objectName: panes.prefix + "typing_state"
                prefix: panes.prefix
                // The controller counts only the text that it currently works on.
                count: panes.active && source.length > 0 ? panes.translation.counter_text : ""
                hint: panes.editable ? qsTr("Characters are counted in UTF-16 code units.") : ""
                automatic: panes.automatic
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.leftMargin: Theme.gapLarge
                Layout.topMargin: Theme.gapSmall
                spacing: Theme.gap

                Loader {
                    Layout.fillWidth: true
                    active: panes.automatic !== null
                    sourceComponent: HintArea {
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
                }
                Item {
                    Layout.fillWidth: panes.automatic === null
                }
                HintArea {
                    hint: panes.translation.unavailable_text

                    ActionButton {
                        id: translate
                        objectName: panes.prefix + "translate"
                        primary: panes.translateFirst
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

        LanguageHeading {
            id: targetHeading
            objectName: "target_languages"
            x: Theme.resultMargin - Theme.gap
            y: 8
            most: parent.width - x - 14 - Theme.gap - glossaryButton.width
            label: qsTr("Target language")
            model: panes.shell.target_languages
            code: panes.translation.target_code
            enabled: panes.translation.can_choose_languages
            onChosen: code => panes.translation.choose_target(code)
        }
        GlossaryButton {
            id: glossaryButton
            objectName: "glossary_button"
            anchors.right: parent.right
            anchors.rightMargin: 14
            y: 10
            glossaries: panes.shell.glossary_panel
            // The name of the language goes first.
            collapsed: targetHeading.x + targetHeading.wanted + Theme.gap + fullWidth + 14 > parent.width
            onClicked: glossaryPanel.visible ? glossaryPanel.close() : glossaryPanel.open()

            GlossaryPanel {
                id: glossaryPanel
                objectName: "glossary_panel"
                x: glossaryButton.width - width
                y: glossaryButton.height + 6
                glossaries: panes.shell.glossary_panel
                onAllRequested: panes.glossariesRequested()
            }
        }
        ColumnLayout {
            anchors.fill: parent
            anchors.topMargin: Theme.sheetHead
            spacing: 0

            TextPane {
                id: result
                objectName: panes.prefix + "result_pane"
                Layout.fillWidth: true
                Layout.fillHeight: true
                upperMargin: Theme.gapSmall
                sideMargin: Theme.resultMargin
                editorName: panes.prefix + "result_text"
                label: qsTr("Translation result")
                outdated: panes.automatic?.outdated ?? false
                placeholder: panes.editable ? qsTr("Translation") : ""
                onCursorMoved: position => panes.inspected(position, false)
                readOnly: true
            }
            Loader {
                // Most translations have no hint.
                active: panes.termHint !== null && panes.termHint.text && !panes.termsDiffer
                visible: active
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.topMargin: 0
                Layout.bottomMargin: 0
                sourceComponent: TermHint {
                    color: Theme.surface
                    hint: panes.termHint
                    prefix: panes.prefix
                    visibleRows: panes.height < 420 ? 2 : 4
                }
            }
            // It replaces the hint, which belonged to the other terms.
            Rectangle {
                objectName: panes.prefix + "terms_differ"
                visible: panes.termsDiffer && !panes.working
                Layout.fillWidth: true
                Layout.leftMargin: 14
                Layout.rightMargin: 14
                implicitHeight: Math.max(44, differText.implicitHeight + 2 * Theme.gap)
                radius: Theme.radius
                color: Theme.surface
                border.width: Theme.contrast ? 1 : 0
                border.color: Theme.line

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 14
                    anchors.rightMargin: 5
                    spacing: Theme.gap

                    Icon {
                        size: 14
                        text: "\uE82D"
                        color: Theme.accent
                    }
                    ThemedText {
                        id: differText
                        Layout.fillWidth: true
                        text: qsTr("Translated with other terms.")
                        wrapMode: Text.Wrap
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ActionButton {
                        objectName: panes.prefix + "translate_again"
                        quiet: true
                        enabled: panes.translation.can_translate
                        text: qsTr("Translate again")
                        onClicked: panes.shell.translate()
                    }
                }
            }
            // The progress takes the place of the buttons, so nothing jumps.
            ProgressRow {
                Layout.fillWidth: true
                Layout.margins: 14
                Layout.leftMargin: Theme.resultMargin
                visible: panes.working
                operations: panes.shell.operations_controller
            }
            RowLayout {
                id: footer
                Layout.fillWidth: true
                Layout.margins: 14
                visible: !panes.working
                layoutDirection: Qt.RightToLeft
                spacing: Theme.gap

                // Its own width would follow the buttons.
                readonly property bool tight: resultSheet.width < 380

                ActionButton {
                    objectName: panes.prefix + "copy_result"
                    enabled: result.length > 0 && !panes.translation.is_loading
                    raised: true
                    glyph: "\uE8C8"
                    text: qsTr("Copy")
                    onClicked: panes.copyRequested()
                }
                StarButton {
                    objectName: panes.prefix + "star"
                    visible: panes.savable
                    bare: footer.tight
                    quiet: true
                    saved: panes.shell.is_starred
                    enabled: panes.shell.can_star
                    onClicked: panes.shell.toggle_star()
                }
                Item {
                    Layout.fillWidth: true
                }
            }
        }
    }

    PaneDivider {
        objectName: panes.prefix + "divider"
        x: panes.sourceWidth
        width: Theme.sheetGap
        height: parent.height
        onMoved: distance => panes.share = panes.allowedWidth(panes.sourceWidth + distance) / (panes.width - Theme.sheetGap)
    }
}
