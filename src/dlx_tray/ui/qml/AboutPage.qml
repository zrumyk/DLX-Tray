import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ScrollView {
    id: page

    required property var shell
    readonly property var updates: shell.update_controller

    contentWidth: availableWidth

    Rectangle {
        width: Math.min(700, page.availableWidth)
        height: content.implicitHeight + 2 * Theme.gapHuge
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        ColumnLayout {
            id: content
            anchors.fill: parent
            anchors.margins: Theme.gapHuge
            spacing: Theme.gapLarge

            RowLayout {
                spacing: Theme.gapLarge

                Image {
                    source: page.shell.icon_url
                    // The largest picture in the icon file comes last.
                    currentFrame: frameCount - 1
                    Layout.preferredWidth: 48
                    Layout.preferredHeight: 48
                    mipmap: true
                    Accessible.ignored: true
                }
                ColumnLayout {
                    spacing: 0

                    ThemedText {
                        text: "DLX Tray"
                        font.pixelSize: Theme.titleText
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.Heading
                    }
                    ThemedText {
                        objectName: "version"
                        text: qsTr("Version %1").arg(page.shell.version)
                        color: Theme.muted
                    }
                }
            }
            RowLayout {
                spacing: Theme.gapMedium

                ActionButton {
                    objectName: "check_updates_now"
                    glyph: "\uE72C"
                    text: qsTr("Check for updates")
                    enabled: page.updates.can_check
                    onClicked: page.updates.check()
                }
                Icon {
                    visible: outcome.text
                    size: 13
                    text: ({
                            checking: "\uE895",
                            current: "\uE73E",
                            available: "\uE896"
                        })[page.updates.status_kind] ?? "\uE7BA"
                    color: page.updates.status_kind === "problem" ? Theme.warn : page.updates.status_kind === "checking" ? Theme.muted : Theme.accent
                }
                ThemedText {
                    id: outcome
                    objectName: "update_status"
                    Layout.fillWidth: true
                    text: page.updates.status
                    font.pixelSize: Theme.noteText
                    wrapMode: Text.Wrap
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                    Accessible.ignored: !text
                }
                Connections {
                    target: page.updates

                    function onAnnounced(message: string): void {
                        page.Accessible.announce(message);
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            ColumnLayout {
                spacing: Theme.gapSmall

                ThemedText {
                    text: qsTr("DLX Tray: MIT License")
                }
                ThemedText {
                    text: qsTr("Bundled DLX: MIT License")
                }
                ThemedText {
                    text: qsTr("Tesseract and its language models: Apache License 2.0")
                }
                ThemedText {
                    Layout.fillWidth: true
                    text: qsTr("Qt and PySide6: GNU Lesser General Public License, version 3 (LGPLv3).")
                    wrapMode: Text.Wrap
                }
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            ThemedText {
                Layout.fillWidth: true
                text: qsTr("Diagnostics contain versions, service states and recent log entries, without your texts or keys.")
                color: Theme.muted
                wrapMode: Text.Wrap
            }
            Flow {
                Layout.fillWidth: true
                spacing: Theme.gap

                ActionButton {
                    objectName: "copy_diagnostics"
                    glyph: "\uE8C8"
                    text: qsTr("Copy diagnostics")
                    onClicked: page.shell.copy_diagnostics()
                }
                ActionButton {
                    objectName: "exit"
                    text: qsTr("Exit DLX Tray")
                    onClicked: page.shell.exit_application()
                }
            }
            ThemedText {
                id: feedback
                objectName: "diagnostics_message"
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: text
                text: page.shell.diagnostics_message
                Accessible.role: Accessible.AlertMessage
                onTextChanged: if (feedback.text) feedback.Accessible.announce(feedback.text)
            }
        }
    }
}
