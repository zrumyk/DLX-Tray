pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

Item {
    id: page

    required property var shell
    readonly property var images: shell.images_page
    readonly property bool narrow: width < 700
    readonly property bool empty: images.stage === "empty"
    readonly property real neededHeight: 360

    function takeFocus(): void {
        if (images.stage === "text")
            pane.takeFocus();
        else if (empty)
            capture.forceActiveFocus(Qt.OtherFocusReason);
        else
            closeButton.forceActiveFocus(Qt.OtherFocusReason);
    }

    Connections {
        target: page.images
        function onStage_changed(): void {
            if (page.images.stage === "text")
                pane.showStart();
            // The control that had the focus can be gone.
            if (page.visible)
                page.takeFocus();
            if (page.images.notice.title === undefined && page.images.stage === "text")
                page.Accessible.announce(qsTr("Text recognised. Check it before translating."));
        }
        function onNotice_changed(): void {
            const notice = page.images.notice;
            if (page.visible && notice.title !== undefined)
                page.Accessible.announce(`${notice.title}. ${notice.text}`, Accessible.Assertive);
        }
    }
    FileDialog {
        id: openDialog
        objectName: "image_dialog"
        title: qsTr("Open image")
        nameFilters: [qsTr("Images (*.png *.jpg *.jpeg *.bmp)")]
        onVisibleChanged: page.shell.set_file_dialog_open(visible)
        onAccepted: page.shell.open_images([selectedFile])
    }
    Shortcut {
        sequences: [StandardKey.Open]
        enabled: page.visible && !page.shell.dialog_open
        onActivated: openDialog.open()
    }
    // A focused editor handles the key itself.
    Shortcut {
        sequences: [StandardKey.Paste]
        enabled: page.visible && !page.shell.dialog_open
        onActivated: page.shell.paste_image()
    }
    Shortcut {
        sequences: [StandardKey.Cancel]
        enabled: page.visible && !page.empty && !page.shell.dialog_open
        onActivated: page.images.close()
    }
    Shortcut {
        sequences: ["Ctrl+Return", "Ctrl+Enter"]
        autoRepeat: false
        enabled: page.visible && translate.enabled && !page.shell.dialog_open
        onActivated: page.shell.translate_image()
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.gapMedium

        RowLayout {
            spacing: Theme.gap

            ElidedText {
                // A long label must not push the buttons out of the window.
                id: languageLabel
                Layout.fillWidth: true
                Layout.preferredWidth: labelWidth.advanceWidth + 1
                Layout.maximumWidth: labelWidth.advanceWidth + 1
                text: page.narrow ? qsTr("Language:") : qsTr("Language of the text in the image:")
                color: Theme.muted
                Accessible.ignored: true

                TextMetrics {
                    id: labelWidth
                    font: languageLabel.font
                    text: languageLabel.text
                }
            }
            OptionPicker {
                objectName: "image_languages"
                Layout.preferredWidth: 258
                label: qsTr("Language of the text in the image")
                model: page.images.languages
                code: page.images.language_code
                onChosen: code => {
                    page.images.choose_language(code);
                    // The user can keep the present text and its language.
                    currentIndex = Qt.binding(() => indexOfValue(page.images.language_code));
                }
            }
            Item {
                Layout.fillWidth: true
                Layout.horizontalStretchFactor: 0
            }
            ActionButton {
                objectName: "image_capture_again"
                visible: !page.empty
                glyph: "\uE7A8"
                text: page.narrow ? "" : qsTr("New capture")
                hint: page.narrow ? qsTr("New capture") : ""
                onClicked: page.shell.capture_screen()
            }
            ActionButton {
                objectName: "image_open_another"
                visible: !page.empty
                glyph: "\uE8E5"
                text: page.narrow ? "" : qsTr("Open…")
                hint: page.narrow ? qsTr("Open…") : ""
                onClicked: openDialog.open()
            }
            ActionButton {
                id: closeButton
                objectName: "image_close"
                visible: !page.empty
                glyph: "\uE711"
                text: page.narrow ? "" : page.images.stage === "reading" ? qsTr("Cancel") : qsTr("Close")
                hint: page.narrow ? (page.images.stage === "reading" ? qsTr("Cancel") : qsTr("Close")) : ""
                onClicked: page.images.close()
            }
        }
        WarningNote {
            objectName: "image_notice"
            Layout.fillWidth: true
            visible: page.images.stage !== "nothing" && title
            title: page.images.notice.title ?? ""
            text: page.images.notice.text ?? ""
        }
        Rectangle {
            visible: page.empty
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: Theme.panelRadius
            color: Theme.sunken
            border.color: Theme.control

            ColumnLayout {
                anchors.centerIn: parent
                width: Math.min(parent.width - 2 * Theme.gapHuge, 560)
                spacing: Theme.gapMedium

                Icon {
                    Layout.alignment: Qt.AlignHCenter
                    text: "\uEB9F"
                    size: 34
                    color: Theme.accent
                }
                ThemedText {
                    Layout.fillWidth: true
                    text: qsTr("Translate text from an image")
                    font.pixelSize: Theme.titleText
                    font.weight: Font.DemiBold
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
                ThemedText {
                    Layout.fillWidth: true
                    text: qsTr("Capture an area of the screen, drop a PNG, JPG or BMP file here, or paste an image: Ctrl+V. You check the recognised text first.")
                    color: Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter
                    spacing: Theme.gap

                    ActionButton {
                        id: capture
                        objectName: "image_capture"
                        primary: true
                        glyph: "\uE7A8"
                        text: qsTr("Capture the screen")
                        onClicked: page.shell.capture_screen()
                    }
                    ActionButton {
                        objectName: "image_open"
                        glyph: "\uE8E5"
                        text: qsTr("Open file…")
                        onClicked: openDialog.open()
                    }
                }
                ThemedText {
                    objectName: "image_privacy"
                    Layout.fillWidth: true
                    text: (page.images.shortcut ? qsTr("Capture from any app: %1.").arg(page.images.shortcut) + " " : "") + qsTr("The image never leaves this computer and is not saved.")
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                }
            }
        }
        Rectangle {
            visible: !page.empty
            Layout.fillWidth: true
            Layout.fillHeight: true
            radius: Theme.panelRadius
            color: Theme.surface
            border.color: Theme.line

            Rectangle {
                id: pictureSide
                x: 1
                y: 1
                width: Math.round(parent.width / 2) - 1
                height: parent.height - 2
                radius: Theme.panelRadius
                color: Theme.sunken

                ThemedText {
                    id: pictureLabel
                    x: Theme.gapLarge
                    y: Theme.gapMedium
                    text: qsTr("Image")
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    Accessible.ignored: true
                }
                Image {
                    objectName: "image_preview"
                    anchors.centerIn: parent
                    anchors.verticalCenterOffset: 12
                    // A small capture is not enlarged.
                    width: Math.min(parent.width - 2 * Theme.gapLarge, page.images.picture_size.width / Screen.devicePixelRatio)
                    height: Math.min(parent.height - 56, page.images.picture_size.height / Screen.devicePixelRatio)
                    source: page.images.picture
                    cache: false
                    fillMode: Image.PreserveAspectFit
                    mipmap: true
                    Accessible.role: Accessible.Graphic
                    Accessible.name: qsTr("The image that was read")
                }
            }
            Rectangle {
                anchors.left: pictureSide.right
                width: 1
                height: parent.height
                color: Theme.line
            }
            ColumnLayout {
                anchors.left: pictureSide.right
                anchors.leftMargin: 1
                anchors.right: parent.right
                anchors.top: parent.top
                anchors.bottom: parent.bottom
                spacing: 0

                ThemedText {
                    Layout.leftMargin: Theme.gapLarge
                    Layout.topMargin: Theme.gapMedium
                    text: qsTr("Recognised text")
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                    Accessible.ignored: true
                }
                WarningNote {
                    objectName: "image_doubt"
                    Layout.fillWidth: true
                    Layout.margins: Theme.gapMedium
                    Layout.bottomMargin: 0
                    visible: page.images.doubtful
                    text: qsTr("The text is uncertain. Compare it with the image before you translate it.") + (page.images.is_automatic ? " " + qsTr("If it is in another language, choose it above.") : "")
                }
                TextPane {
                    id: pane
                    objectName: "image_pane"
                    visible: page.images.stage === "text"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    label: qsTr("Recognised text")
                    placeholder: qsTr("The text is empty.")
                    editorName: "image_text"
                    paste: () => page.shell.paste_only_image()
                    finishInput: () => page.shell.finish_input()
                }
                ColumnLayout {
                    visible: page.images.stage === "reading"
                    Layout.fillWidth: true
                    Layout.margins: Theme.gapLarge
                    spacing: Theme.gapMedium

                    BusyIndicator {
                        id: busy
                        Layout.alignment: Qt.AlignHCenter
                        implicitWidth: 32
                        implicitHeight: 32
                        running: visible
                        palette.dark: Theme.accent
                        Accessible.ignored: true
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        text: qsTr("Reading the text… Esc cancels.")
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
                ColumnLayout {
                    objectName: "image_nothing"
                    visible: page.images.stage === "nothing"
                    Layout.fillWidth: true
                    Layout.margins: Theme.gapLarge
                    spacing: Theme.gap

                    Icon {
                        text: "\uE946"
                        size: 24
                        color: Theme.accent
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        text: page.images.notice.title ?? ""
                        font.pixelSize: Theme.headingText
                        font.weight: Font.DemiBold
                        wrapMode: Text.Wrap
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ThemedText {
                        Layout.fillWidth: true
                        text: page.images.notice.text ?? ""
                        color: Theme.muted
                        wrapMode: Text.Wrap
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                }
                Item {
                    visible: page.images.stage !== "text"
                    Layout.fillHeight: true
                }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.preferredHeight: 1
                    color: Theme.line
                }
                RowLayout {
                    Layout.margins: 10
                    Layout.leftMargin: Theme.gapLarge
                    spacing: Theme.gap

                    ElidedText {
                        objectName: "image_state"
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        text: page.images.stage !== "text" ? "" : page.shell.translation_controller.can_start ? qsTr("Not sent yet") : page.shell.translation_controller.unavailable_text || qsTr("Another task is running")
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                        Accessible.role: Accessible.StaticText
                        Accessible.name: text
                    }
                    ActionButton {
                        id: translate
                        objectName: "image_translate"
                        primary: true
                        enabled: page.images.has_text && page.shell.translation_controller.can_start
                        text: qsTr("Translate")
                        onClicked: page.shell.translate_image()
                    }
                }
            }
        }
    }
}
