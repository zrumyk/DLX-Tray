import QtQuick
import QtQuick.Layouts

RowLayout {
    id: bar

    required property var shell
    readonly property var translation: shell.translation_controller
    // A search in the property of the shell would convert the whole list for every item.
    readonly property var sourceLanguages: shell.source_languages

    spacing: Theme.gap

    RowLayout {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        spacing: Theme.gapMedium

        OptionPicker {
            objectName: "source_languages"
            label: qsTr("Source language")
            model: bar.sourceLanguages
            code: bar.translation.source_code
            enabled: bar.translation.can_choose_languages
            onChosen: code => bar.translation.choose_source(code)
        }
        ElidedText {
            id: detected
            objectName: "detected_language"
            Layout.fillWidth: true
            Layout.preferredWidth: 1
            // An unknown code finds nothing.
            readonly property var language: bar.sourceLanguages.find(item => item.code === bar.translation.detected_code)
            readonly property string sentence: language ? qsTr("Detected: %1").arg(language.name) : ""
            text: metrics.advanceWidth <= width ? sentence : language.name
            hint: truncated || text !== sentence ? sentence : ""
            Accessible.role: Accessible.StaticText
            Accessible.name: sentence
            Accessible.ignored: !sentence
            color: Theme.muted
            font.pixelSize: Theme.noteText

            TextMetrics {
                id: metrics
                font: detected.font
                text: detected.sentence
            }
        }
    }
    HintArea {
        hint: swap.hint

        ActionButton {
            id: swap
            objectName: "swap"
            glyph: "\uE8AB"
            quiet: true
            enabled: bar.translation.can_swap
            hint: bar.translation.knows_source_language ? qsTr("Swap languages and texts") : qsTr("Translate to detect the source language, or choose it to swap.")
            onClicked: bar.translation.swap()
        }
    }
    RowLayout {
        // The detected language needs the free half of a narrow window.
        Layout.fillWidth: bar.width > 700
        Layout.preferredWidth: Layout.fillWidth ? 1 : implicitWidth

        OptionPicker {
            objectName: "target_languages"
            Layout.preferredWidth: bar.width > 700 ? implicitWidth : 160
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
