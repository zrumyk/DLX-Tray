pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// What stopped AI, why, and what helps. It stands on the sheet, and the first button is the one that helps.
Rectangle {
    id: card

    required property var shell
    // The page that it is on.
    required property string place
    readonly property var problem: shell.ai_problem.page === place ? shell.ai_problem : null
    readonly property bool shown: problem !== null

    // The buttons go with the answer, so the keyboard needs another place.
    signal answered(bool goesOn)

    function takeFocus(): void {
        const first = buttons.itemAt(0) as Item;
        if (first)
            first.forceActiveFocus(Qt.OtherFocusReason);
    }

    implicitHeight: words.implicitHeight + 28
    radius: 10
    color: Theme.surface
    border.color: Theme.contrast ? Theme.line : Theme.warn
    Accessible.role: Accessible.AlertMessage
    Accessible.name: shown ? `${problem.title}. ${problem.text}` : ""

    // The user can be anywhere on the page, but a translation that waits needs an answer.
    onVisibleChanged: if (visible && problem?.waits)
        Qt.callLater(card.takeFocus)

    Icon {
        x: 14
        y: 14
        height: 20
        size: 15
        text: "\uE7BA"
        color: Theme.warn
    }
    ColumnLayout {
        id: words
        x: 40
        y: 14
        width: parent.width - 54
        spacing: 6

        ThemedText {
            objectName: "ai_problem_title"
            Layout.fillWidth: true
            text: card.problem?.title ?? ""
            wrapMode: Text.Wrap
            font.weight: Font.DemiBold
            Accessible.ignored: true
        }
        ThemedText {
            objectName: "ai_problem_text"
            Layout.fillWidth: true
            visible: text
            text: card.problem?.text ?? ""
            wrapMode: Text.Wrap
            color: Theme.muted
            font.pixelSize: Theme.noteText
            Accessible.ignored: true
        }
        Flow {
            Layout.fillWidth: true
            Layout.topMargin: 2
            spacing: Theme.gap

            Repeater {
                id: buttons
                model: card.problem?.actions ?? []

                ActionButton {
                    required property int index
                    required property var modelData

                    objectName: "ai_problem_" + modelData.code
                    primary: index === 0
                    // The standard translation has the colour of its sheet.
                    ai: modelData.code !== "standard"
                    text: modelData.label
                    onClicked: {
                        const code = modelData.code;
                        // An action that opens Settings then moves the focus on to its field.
                        card.answered(code === "continue" || code === "skip");
                        card.shell.answer_problem(code);
                    }
                }
            }
        }
    }
}
