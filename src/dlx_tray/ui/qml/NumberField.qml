pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A number with a fixed count of decimals. Its integer value counts the last of them.
SpinBox {
    id: field

    property string label
    property int decimals: 0
    readonly property real scale10: Math.pow(10, decimals)

    padding: 0
    leftPadding: 0
    rightPadding: 0
    implicitWidth: 140
    implicitHeight: Theme.controlHeight
    editable: true
    // Save must see the number before the field loses the focus.
    live: true
    opacity: enabled ? 1 : Theme.disabledOpacity
    Accessible.name: label
    font.family: Theme.textFont
    font.pixelSize: Theme.bodyText
    validator: RegularExpressionValidator {
        regularExpression: field.decimals ? /[0-9]{1,2}([.,][0-9]{0,3})?/ : /[0-9]{1,10}/
    }
    textFromValue: (value, locale) => {
        if (!decimals)
            return String(value);
        // Zeros at the end say nothing, but one decimal shows that the number can have them.
        const digits = (value / scale10).toFixed(decimals).replace(/(\.\d+?)0+$/, "$1");
        return digits.replace(".", locale.decimalPoint);
    }
    valueFromText: (text, locale) => text ? Math.round(Number(text.replace(",", ".")) * scale10) : value

    contentItem: TextInput {
        leftPadding: Theme.gapMedium
        rightPadding: 28
        font: field.font
        color: Theme.ink
        selectionColor: Theme.accent
        selectedTextColor: Theme.accentInk
        verticalAlignment: TextInput.AlignVCenter
        selectByMouse: true
        clip: true
        readOnly: !field.editable
        validator: field.validator
        Accessible.ignored: true
        Component.onCompleted: text = field.displayText
        // A binding would complete a number that is still being typed.
        onActiveFocusChanged: if (!activeFocus) text = field.displayText
    }
    onDisplayTextChanged: {
        const input = contentItem as TextInput;
        if (input && (!input.activeFocus || valueFromText(input.text, locale) !== value))
            input.text = displayText;
    }
    up.indicator: Arrow {
        y: 1
        glyph: "\uE70E"
        active: field.up.hovered
    }
    down.indicator: Arrow {
        y: field.height / 2
        glyph: "\uE70D"
        active: field.down.hovered
    }
    background: Rectangle {
        radius: Theme.radius
        color: Theme.surface
        border.width: field.activeFocus ? Theme.focusWidth : 1
        border.color: field.activeFocus ? Theme.accent : Theme.control
    }

    component Arrow: Rectangle {
        property alias glyph: icon.text
        property bool active

        x: field.width - width - 3
        implicitWidth: 24
        implicitHeight: field.height / 2 - 1
        color: active ? Theme.hover : "transparent"
        radius: Theme.gapSmall

        Icon {
            id: icon
            anchors.centerIn: parent
            size: 9
            color: Theme.muted
        }
    }
}
