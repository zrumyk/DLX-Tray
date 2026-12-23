pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic

// A number with a limited count of decimals. It reports every valid number while it is typed,
// and an unfinished text returns to the last valid number when the field loses the focus.
InputField {
    id: field

    property string label
    property int decimals: 0
    property real value
    property real from: 0
    property real to: 2147483647
    property real stepSize: 1
    property string acceptedText

    signal edited(value: real)

    function parse(text: string): real {
        return /[0-9]/.test(text) ? Number(text.replace(",", ".")) : NaN;
    }
    function showValue(): void {
        // Zeros at the end say nothing, but one decimal shows that the number can have them.
        const digits = decimals ? value.toFixed(decimals).replace(/(\.\d+?)0+$/, "$1") : String(value);
        text = digits.replace(".", Qt.locale().decimalPoint);
        acceptedText = text;
    }
    function step(count: int): void {
        const next = Number((value + count * stepSize).toFixed(decimals));
        edited(Math.max(from, Math.min(to, next)));
        showValue();
    }

    implicitWidth: 140
    rightPadding: 32
    Accessible.name: label
    validator: RegularExpressionValidator {
        regularExpression: field.decimals ? /[0-9]*([.,][0-9]{0,3})?/ : /[0-9]*/
    }
    Component.onCompleted: showValue()
    onValueChanged: if (!activeFocus || parse(text) !== value) showValue()
    onActiveFocusChanged: if (!activeFocus) showValue()
    onAccepted: showValue()
    onTextEdited: {
        const number = parse(text);
        if (number > to) {
            const position = cursorPosition - (text.length - acceptedText.length);
            text = acceptedText;
            cursorPosition = Math.max(0, Math.min(text.length, position));
            return;
        }
        acceptedText = text;
        if (number >= from)
            edited(number);
    }
    Keys.onUpPressed: step(1)
    Keys.onDownPressed: step(-1)

    Arrow {
        objectName: field.objectName + "_up"
        y: 1
        glyph: "\uE70E"
        onClicked: field.step(1)
    }
    Arrow {
        objectName: field.objectName + "_down"
        y: field.height / 2
        glyph: "\uE70D"
        onClicked: field.step(-1)
    }

    component Arrow: AbstractButton {
        id: arrow

        property string glyph

        x: field.width - width - 3
        width: 24
        height: field.height / 2 - 1
        autoRepeat: true
        focusPolicy: Qt.NoFocus
        hoverEnabled: true
        // The Up and Down keys do the same.
        Accessible.ignored: true

        contentItem: Icon {
            text: arrow.glyph
            size: 9
            color: Theme.muted
        }
        background: Rectangle {
            radius: Theme.gapSmall
            color: arrow.hovered ? Theme.hover : "transparent"
        }
        HoverHandler {
            cursorShape: Qt.ArrowCursor
        }
    }
}
