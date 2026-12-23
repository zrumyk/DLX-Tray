import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Choices for AI translation, shown while it is on.
Rectangle {
    id: panel

    required property var tools

    signal glossaryRequested

    implicitHeight: content.implicitHeight + 2 * Theme.gapMedium
    radius: Theme.panelRadius
    color: Theme.surface
    border.color: Theme.line
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("AI translation")

    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: Theme.gapMedium
        spacing: Theme.gap

        Flow {
            Layout.fillWidth: true
            spacing: Theme.gap

            OptionPicker {
                objectName: "ai_register"
                width: 180
                label: qsTr("Register")
                model: panel.tools.registers
                code: panel.tools.register
                enabled: panel.tools.can_change
                onChosen: code => panel.tools.choose_register(code)
            }
            ActionButton {
                objectName: "ai_glossary"
                glyph: "\uE82D"
                enabled: panel.tools.can_change
                text: glossaryLabel.elidedText
                hint: panel.tools.glossary_name
                Accessible.name: glossaryLabel.text
                onClicked: panel.glossaryRequested()

                TextMetrics {
                    id: glossaryLabel
                    font.family: Theme.textFont
                    font.pixelSize: Theme.bodyText
                    elide: Qt.ElideRight
                    elideWidth: 200
                    text: panel.tools.glossary_name ? qsTr("Glossary: %1").arg(panel.tools.glossary_name) : qsTr("Choose glossary…")
                }
            }
            ActionButton {
                objectName: "ai_extract"
                enabled: panel.tools.can_extract
                text: qsTr("Extract terms…")
                onClicked: panel.tools.extract_terms()
            }
            ThemedCheck {
                objectName: "ai_inspector"
                text: qsTr("Inspector")
                checked: panel.tools.inspector
                onToggled: panel.tools.show_inspector(checked)
            }
        }
        GridLayout {
            columns: panel.width > 760 ? 2 : 1
            columnSpacing: Theme.gapLarge
            rowSpacing: Theme.gapSmall

            Row {
                spacing: Theme.gapMedium
                enabled: panel.tools.can_change

                ThemedCheck {
                    objectName: "ai_notes"
                    text: qsTr("Philological notes")
                    checked: panel.tools.include_notes
                    onToggled: panel.tools.set_include_notes(checked)
                }
                ThemedCheck {
                    objectName: "ai_deep"
                    text: qsTr("Deep analysis")
                    checked: panel.tools.deep
                    onToggled: panel.tools.set_deep(checked)
                }
                ThemedCheck {
                    objectName: "ai_editorial"
                    text: qsTr("Editorial check")
                    checked: panel.tools.editorial_check
                    Accessible.description: qsTr("Check for translation defects using extra AI quota.")
                    onToggled: panel.tools.set_editorial_check(checked)
                    ToolTip.visible: hovered || visualFocus
                    ToolTip.delay: 600
                    ToolTip.text: Accessible.description
                }
            }
            InputField {
                objectName: "ai_context"
                Layout.fillWidth: true
                enabled: panel.tools.can_change
                placeholderText: qsTr("Context hint")
                Accessible.name: qsTr("Context hint")
                validator: RegularExpressionValidator {
                    regularExpression: /.{0,200}/
                }
                Component.onCompleted: text = panel.tools.style_context
                onTextEdited: panel.tools.set_style_context(text)
            }
        }
    }
}
