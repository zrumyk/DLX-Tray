import QtQuick
import QtQuick.Layouts

// The text of an image seems to be in another language, so nothing is sent before an answer.
Rectangle {
    id: ask

    required property var images
    readonly property var doubt: images.doubt
    readonly property string title: doubt.is_empty ? qsTr("No text found") : doubt.name ? qsTr("The text seems to be in another language: %1").arg(doubt.name) : qsTr("Could not tell the language of the text")
    readonly property string words: doubt.is_empty ? qsTr("If there is a text, choose its language, and the app reads the image again. A larger picture can help. Handwriting is not recognised.") : doubt.name ? qsTr("Nothing was sent. Read the image again?") : qsTr("Nothing was sent. Choose the language, and the app reads the image again. If it is not in the list, the app cannot read it.")

    function takeFocus(): void {
        const first = suggested.visible ? suggested : languages;
        first.forceActiveFocus(Qt.OtherFocusReason);
    }
    function announce(): void {
        Accessible.announce(`${title}. ${words}`, Accessible.Assertive);
    }

    implicitHeight: content.implicitHeight + 2 * Theme.gapMedium
    radius: Theme.radius
    color: Theme.warnSoft
    border.width: Theme.contrast ? 1 : 0
    border.color: Theme.warn

    ColumnLayout {
        id: content
        x: 14
        y: Theme.gapMedium
        width: parent.width - 2 * x
        spacing: Theme.gap

        ThemedText {
            objectName: "doubt_title"
            Layout.fillWidth: true
            text: ask.title
            font.weight: Font.DemiBold
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        ThemedText {
            Layout.fillWidth: true
            text: ask.words
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: text
        }
        Flow {
            Layout.fillWidth: true
            spacing: Theme.gap

            ActionButton {
                id: suggested
                objectName: "doubt_suggested"
                visible: !!ask.doubt.name
                primary: true
                text: qsTr("Read as %1").arg(ask.doubt.name ?? "")
                onClicked: ask.images.read_as(ask.doubt.code)
            }
            OptionPicker {
                id: languages
                objectName: "doubt_languages"
                width: 230
                label: qsTr("Language of the text")
                model: ask.images.languages
                code: ask.images.language_code
                displayText: qsTr("Language of the text…")
                onChosen: code => ask.images.read_as(code)
            }
            ActionButton {
                objectName: "doubt_keep"
                visible: ask.doubt.can_keep ?? false
                text: qsTr("Use it anyway")
                onClicked: ask.images.keep_reading()
            }
        }
    }
}
