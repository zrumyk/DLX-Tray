pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

// Tells what is new and shows the update until the app closes.
ModalDialog {
    id: dialog

    required property var shell
    readonly property var updates: shell.update_controller
    readonly property var texts: updates.dialog
    readonly property string stage: updates.stage
    readonly property bool running: stage === "download" || stage === "starting"
    // The button also knows whether the content of the dialog is in the window.
    readonly property bool shown: visible && close.visible

    visible: stage
    title: texts.title ?? ""
    message: texts.message ?? texts.details ?? ""
    glyph: stage === "error" ? "\uE7BA" : "\uE896"
    glyphColor: stage === "error" ? Theme.warn : Theme.accent
    // Enter must not start a download.
    safeControl: close
    onEscaped: updates.dismiss()
    onShownChanged: updates.set_dialog_shown(shown)
    onStageChanged: if (stage && opened) Qt.callLater(focusSafeControl)

    ScrollView {
        id: view
        Layout.fillWidth: true
        // Long notes scroll, so the buttons stay in a small window.
        Layout.preferredHeight: Math.min(body.implicitHeight, dialog.room - 166)
        contentWidth: availableWidth
        contentHeight: body.implicitHeight
        ScrollBar.vertical.policy: contentHeight > height ? ScrollBar.AlwaysOn : ScrollBar.AsNeeded

        ColumnLayout {
            id: body
            // The scroll bar needs some room beside the texts.
            width: view.width - (implicitHeight > view.height ? Theme.gapMedium : 0)
            spacing: Theme.gapMedium

            Paragraph {
                objectName: "update_details"
                text: dialog.texts.details ?? ""
                color: Theme.muted
                font.pixelSize: Theme.noteText
            }
            Paragraph {
                visible: points.count
                text: qsTr("What is new")
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }
            Repeater {
                id: points
                model: dialog.texts.points ?? []

                RowLayout {
                    id: point

                    required property string modelData

                    spacing: Theme.gap

                    ThemedText {
                        Layout.alignment: Qt.AlignTop
                        text: "•"
                        color: Theme.accent
                        Accessible.ignored: true
                    }
                    Paragraph {
                        objectName: "update_point"
                        text: point.modelData
                    }
                }
            }
            Paragraph {
                objectName: "update_message"
                text: dialog.texts.message ?? ""
            }
            Paragraph {
                objectName: "update_wait"
                visible: dialog.stage === "offer" && dialog.updates.installed && !dialog.shell.can_update
                text: qsTr("Wait until the current task ends, or cancel it, to update the app.")
            }
            ColumnLayout {
                visible: dialog.running
                spacing: Theme.gap

                ProgressBar {
                    id: bar
                    objectName: "update_progress"
                    Layout.fillWidth: true
                    value: dialog.stage === "starting" ? 1 : dialog.updates.progress
                    Accessible.name: qsTr("Download progress")

                    background: Rectangle {
                        implicitHeight: 4
                        radius: 2
                        color: Theme.line
                    }
                    contentItem: Item {
                        Rectangle {
                            width: parent.width * bar.position
                            height: parent.height
                            radius: 2
                            color: Theme.accent
                        }
                    }
                }
                Paragraph {
                    objectName: "update_progress_text"
                    text: dialog.updates.progress_text
                    color: Theme.muted
                    font.pixelSize: Theme.noteText
                }
            }
            Rectangle {
                Layout.fillWidth: true
                visible: warning.text
                implicitHeight: warning.implicitHeight + 2 * Theme.gap
                radius: Theme.radius
                color: Theme.warnSoft
                border.width: Theme.currentFrame
                border.color: Theme.warn

                Icon {
                    x: Theme.gapMedium
                    y: Theme.gap
                    height: 20
                    size: 14
                    text: "\uE7BA"
                    color: Theme.warn
                }
                ThemedText {
                    id: warning
                    objectName: "update_warning"
                    x: 36
                    y: Theme.gap
                    width: parent.width - x - Theme.gapMedium
                    text: dialog.texts.warning ?? ""
                    wrapMode: Text.Wrap
                }
            }
            Paragraph {
                objectName: "update_note"
                text: dialog.texts.note ?? ""
                color: Theme.muted
                font.pixelSize: Theme.noteText
            }
        }
    }
    RowLayout {
        Layout.topMargin: Theme.gapSmall
        spacing: Theme.gap

        ActionButton {
            objectName: "update_link"
            visible: text
            quiet: true
            text: dialog.texts.link ?? ""
            onClicked: dialog.updates.open_page()
        }
        Item {
            Layout.fillWidth: true
        }
        ActionButton {
            id: close
            objectName: "update_close"
            enabled: dialog.stage !== "starting"
            text: dialog.stage === "offer" ? qsTr("Later") : dialog.stage === "error" ? qsTr("Close") : qsTr("Cancel")
            onClicked: dialog.updates.dismiss()
        }
        ActionButton {
            objectName: "update_retry"
            visible: dialog.texts.can_retry ?? false
            primary: true
            text: qsTr("Try again")
            onClicked: dialog.updates.start()
        }
        ActionButton {
            objectName: "update_start"
            visible: dialog.stage === "offer" && dialog.updates.installed
            primary: true
            enabled: dialog.shell.can_update
            text: qsTr("Update")
            onClicked: dialog.updates.request()
        }
    }

    component Paragraph: ThemedText {
        Layout.fillWidth: true
        visible: text
        wrapMode: Text.Wrap
    }
}
