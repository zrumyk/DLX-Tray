pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// The source and the result side by side, for a text or a file.
Rectangle {
    id: panes

    required property var shell
    readonly property var translation: shell.translation_controller
    // Whether the controller works on these texts and not on those of the other page.
    property bool active: true
    property bool editable: true
    // False once another action is the obvious next step.
    property bool translateFirst: true
    // Whether a new translation is on its way to replace the shown one.
    property bool outdated: false
    // Whether the result can be starred.
    property bool savable: false
    // Glossary terms that the result does not have.
    property var termHint: null
    // Distinguishes the object names of the two pages.
    property string prefix
    // The part of the width that the source takes. The user can drag the border.
    property real share: 0.5
    readonly property real sourceWidth: allowedWidth((width - 1) * share)

    // Both panes keep room for their buttons.
    function allowedWidth(wanted: real): real {
        const least = Math.min(260, (width - 1) / 2);
        return Math.round(Math.max(least, Math.min(width - 1 - least, wanted)));
    }

    signal copyRequested
    // The user went to another place in the source or in the result.
    signal inspected(position: int, inSource: bool)

    function takeFocus(): void {
        source.takeFocus();
    }
    function focusTranslate(): void {
        translate.forceActiveFocus(Qt.TabFocusReason);
    }

    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.line

    ColumnLayout {
        width: panes.sourceWidth
        height: parent.height
        spacing: 0

        PaneTitle {
            text: source.label
        }
        TextPane {
            id: source
            objectName: panes.prefix + "source_pane"
            Layout.fillWidth: true
            Layout.fillHeight: true
            editorName: panes.prefix + "source_text"
            label: qsTr("Source text")
            placeholder: panes.editable ? qsTr("Enter text to translate") : ""
            readOnly: !panes.editable
            // Nothing may change while a translation or a file operation runs.
            locked: panes.translation.is_loading || !panes.translation.can_choose_languages
            insert: (start, end, text) => panes.shell.insert_text(start, end, text)
            finishInput: () => panes.shell.finish_input()
            onCursorMoved: position => panes.inspected(position, true)
            paste: (start, end) => panes.shell.paste_text(start, end)
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.line
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.margins: 10
            Layout.leftMargin: Theme.gapLarge
            spacing: Theme.gap

            ElidedText {
                objectName: panes.prefix + "counter"
                Layout.fillWidth: true
                // The controller counts only the text that it currently works on.
                text: panes.active ? panes.translation.counter_text : ""
                color: Theme.muted
                font.pixelSize: Theme.noteText
                hint: !panes.editable ? "" : qsTr("Characters are counted in UTF-16 code units.")
                Accessible.role: Accessible.StaticText
                Accessible.name: text
                Accessible.description: hint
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
    Rectangle {
        x: panes.sourceWidth
        width: 1
        height: parent.height
        color: Theme.line
    }
    ColumnLayout {
        anchors.right: parent.right
        width: panes.width - 1 - panes.sourceWidth
        height: parent.height
        spacing: 0

        PaneTitle {
            text: result.label
        }
        TextPane {
            id: result
            objectName: panes.prefix + "result_pane"
            Layout.fillWidth: true
            Layout.fillHeight: true
            editorName: panes.prefix + "result_text"
            label: qsTr("Translation result")
            outdated: panes.outdated
            placeholder: panes.editable ? qsTr("Translation") : ""
            onCursorMoved: position => panes.inspected(position, false)
            readOnly: true
        }
        Loader {
            // Most translations have no hint.
            active: panes.termHint !== null && panes.termHint.text
            visible: active
            Layout.fillWidth: true
            Layout.margins: Theme.gapMedium
            Layout.topMargin: 0
            sourceComponent: TermHint {
                hint: panes.termHint
                prefix: panes.prefix
                visibleRows: panes.height < 420 ? 2 : 4
            }
        }
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: Theme.line
        }
        RowLayout {
            id: footer
            Layout.fillWidth: true
            Layout.margins: 10
            layoutDirection: Qt.RightToLeft
            spacing: Theme.gap

            // Its own width would follow the buttons.
            readonly property bool tight: panes.width - panes.sourceWidth < 380

            ActionButton {
                objectName: panes.prefix + "copy_result"
                enabled: result.length > 0 && !panes.translation.is_loading
                glyph: "\uE8C8"
                text: footer.tight && panes.savable ? qsTr("Copy") : qsTr("Copy result")
                onClicked: panes.copyRequested()
            }
            StarButton {
                objectName: panes.prefix + "star"
                visible: panes.savable
                bare: footer.tight
                saved: panes.shell.is_starred
                enabled: panes.shell.can_star
                onClicked: panes.shell.toggle_star()
            }
            Item {
                Layout.fillWidth: true
            }
        }
    }

    PaneDivider {
        objectName: panes.prefix + "divider"
        // The scroll bar of the source ends at the border, so only the margin of the result is free.
        x: panes.sourceWidth
        width: Theme.gap
        height: parent.height
        onMoved: distance => panes.share = panes.allowedWidth(panes.sourceWidth + distance) / (panes.width - 1)
    }

    // Read-only texts have no placeholder that would name them.
    component PaneTitle: ThemedText {
        Layout.leftMargin: Theme.gapLarge + Theme.gapSmall
        Layout.topMargin: Theme.gapMedium
        visible: !panes.editable
        color: Theme.muted
        font.pixelSize: Theme.noteText
        Accessible.ignored: true
    }
}
