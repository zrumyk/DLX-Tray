import QtQuick
import QtQuick.Layouts

// The text is already in the target language. One button translates it into the second one.
Rectangle {
    id: note

    required property var second
    property bool ai: false
    property bool usable: true
    property string unavailable
    // Otherwise the button stands below the words and has only the name of the language.
    readonly property bool beside: width - 19 >= mark.width + words.implicitWidth + full.advanceWidth + 30 + 2 * Theme.gap

    signal triggered

    implicitHeight: grid.implicitHeight + 2 * (beside ? 5 : Theme.gap)
    radius: Theme.radius
    color: Theme.surface
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.line

    TextMetrics {
        id: full
        font.family: Theme.textFont
        font.pixelSize: Theme.bodyText
        text: qsTr("Translate into %1").arg(note.second.name)
    }
    GridLayout {
        id: grid
        x: 14
        y: note.beside ? 5 : Theme.gap
        width: parent.width - x - 5
        columns: note.beside ? 2 : 1
        columnSpacing: Theme.gap
        rowSpacing: 0

        RowLayout {
            Layout.fillWidth: true
            Layout.minimumHeight: note.beside ? Theme.controlHeight : 28
            spacing: Theme.gap

            Icon {
                id: mark
                size: 14
                text: "\uE946"
                color: note.ai ? Theme.ai : Theme.accent
            }
            Item {
                Layout.fillWidth: true
                implicitHeight: (note.beside ? words : brief).height

                ThemedText {
                    id: words
                    objectName: "second_words"
                    visible: note.beside
                    text: qsTr("Already in the target language.")
                    font.pixelSize: Theme.noteText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
                ThemedText {
                    id: brief
                    visible: !note.beside
                    width: parent.width
                    text: qsTr("Already in the target language. Translate into:")
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                    Accessible.role: Accessible.StaticText
                    Accessible.name: words.text
                }
            }
        }
        HintArea {
            hint: note.unavailable

            ActionButton {
                objectName: "translate_into_second"
                enabled: note.usable
                leadsToAi: note.ai
                text: note.beside ? full.text : note.second.name
                Accessible.name: full.text
                Accessible.description: note.unavailable
                onClicked: note.triggered()
            }
        }
    }
}
