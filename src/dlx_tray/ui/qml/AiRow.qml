import QtQuick
import QtQuick.Layouts

// The switch between the standard translation and AI, and what AI has to know.
RowLayout {
    id: row

    required property var tools
    required property var prices
    readonly property bool narrow: width < 760

    spacing: narrow ? 6 : Theme.gap

    AiSwitch {
        objectName: "ai_switch"
        tools: row.tools
    }
    Item {
        Layout.fillWidth: true
        Layout.preferredWidth: 0
    }
    OptionPicker {
        objectName: "ai_register"
        visible: row.tools.ai_mode
        enabled: row.tools.can_change
        // The longest name fits in both languages. With wider letters the buttons go first.
        Layout.fillWidth: true
        Layout.minimumWidth: 90
        Layout.maximumWidth: 172
        Layout.preferredWidth: 172
        listWidth: 330
        label: qsTr("Style")
        model: row.tools.registers
        code: row.tools.register
        onChosen: code => row.tools.choose_register(code)
    }
    ActionButton {
        objectName: "ai_notes"
        visible: row.tools.ai_mode
        enabled: row.tools.can_change
        checkable: true
        checked: row.tools.include_notes
        current: checked
        glyph: checked ? "\uE73E" : "\uE70B"
        glyphColor: checked ? Theme.ai : Theme.ink
        text: qsTr("Notes")
        hint: qsTr("Explains idioms, alternatives and grammar beside the translation.")
        Accessible.checkable: true
        Accessible.checked: checked
        onClicked: {
            row.tools.set_include_notes(checked);
            checked = Qt.binding(() => row.tools.include_notes);
        }
    }
    ActionButton {
        id: more
        objectName: "ai_more"
        visible: row.tools.ai_mode
        opensList: true
        text: row.tools.extras ? qsTr("More: %1").arg(row.tools.extras) : qsTr("More")
        hint: qsTr("Careful mode, editorial check, what the text is about, and terms")
        onClicked: panel.visible ? panel.close() : panel.open()

        AiMorePanel {
            id: panel
            objectName: "ai_more_panel"
            x: more.width - width
            y: more.height + 6
            tools: row.tools
            prices: row.prices
        }
    }
}
