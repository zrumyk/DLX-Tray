pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: cell

    required property bool editable
    required property string label
    required property string value

    signal edited(string text)
    signal keyPressed(var event)

    function edit(): void {
        (field.item as InputField)?.forceActiveFocus(Qt.TabFocusReason);
    }

    ElidedText {
        visible: !cell.editable
        anchors.fill: parent
        rightPadding: Theme.gap
        text: cell.value
        Accessible.ignored: true
    }
    Loader {
        id: field
        active: cell.editable
        anchors.fill: parent
        anchors.rightMargin: Theme.gapSmall
        anchors.topMargin: 4
        anchors.bottomMargin: 4

        sourceComponent: InputField {
            leftPadding: Theme.gap
            rightPadding: Theme.gap
            text: cell.value
            Accessible.name: cell.label
            onTextEdited: cell.edited(text)
            // The field would handle Tab itself before its parents get the key.
            Keys.onPressed: event => cell.keyPressed(event)
            // A long value shows its beginning.
            onTextChanged: if (!activeFocus) showStart()
            onWidthChanged: if (!activeFocus) showStart()
            onActiveFocusChanged: if (!activeFocus) showStart()

            function showStart(): void {
                cursorPosition = 0;
                ensureVisible(0);
            }
        }
    }
}
