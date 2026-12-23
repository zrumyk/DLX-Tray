import QtQuick
import QtQuick.Layouts

RowLayout {
    id: bar

    required property var shell
    readonly property var translation: shell.translation_controller

    spacing: Theme.gap

    RowLayout {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        spacing: Theme.gapMedium

        LanguagePicker {
            objectName: "source_languages"
            label: qsTr("Source language")
            model: bar.shell.source_languages
            code: bar.translation.source_code
            enabled: bar.translation.can_choose_languages
            onChosen: code => bar.translation.choose_source(code)
        }
        ThemedText {
            objectName: "detected_language"
            Layout.fillWidth: true
            // An unknown code finds nothing.
            readonly property var language: bar.shell.source_languages.find(item => item.code === bar.translation.detected_code)
            text: language ? qsTr("Detected: %1").arg(language.name) : ""
            color: Theme.muted
            font.pixelSize: Theme.noteText
            elide: Text.ElideRight
        }
    }
    ActionButton {
        objectName: "swap"
        glyph: "\uE8AB"
        quiet: true
        enabled: bar.translation.can_swap
        hint: qsTr("Swap languages and texts")
        onClicked: bar.translation.swap()
    }
    RowLayout {
        Layout.fillWidth: true
        Layout.preferredWidth: 1

        LanguagePicker {
            objectName: "target_languages"
            label: qsTr("Target language")
            model: bar.shell.target_languages
            code: bar.translation.target_code
            enabled: bar.translation.can_choose_languages
            onChosen: code => bar.translation.choose_target(code)
        }
        Item {
            Layout.fillWidth: true
        }
    }
}
