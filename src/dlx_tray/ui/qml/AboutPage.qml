import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ScrollView {
    id: page

    required property var shell
    readonly property var updates: shell.update_controller

    contentWidth: availableWidth

    GridLayout {
        id: cards
        width: Math.min(1100, page.availableWidth)
        columns: width >= 700 ? 2 : 1
        columnSpacing: Theme.gapMedium
        rowSpacing: Theme.gapMedium

        Card {
            Layout.preferredWidth: cards.columns > 1 ? 380 : cards.width
            Layout.fillWidth: cards.columns === 1

            RowLayout {
                spacing: Theme.gapLarge

                Image {
                    source: page.shell.icon_url
                    // The largest picture in the icon file comes last.
                    currentFrame: frameCount - 1
                    Layout.preferredWidth: 56
                    Layout.preferredHeight: 56
                    mipmap: true
                    Accessible.ignored: true
                }
                ColumnLayout {
                    spacing: 0

                    ThemedText {
                        text: "DLX Tray"
                        font.family: Theme.displayFont
                        font.pixelSize: 24
                        font.weight: Font.DemiBold
                        Accessible.role: Accessible.Heading
                    }
                    ThemedText {
                        objectName: "version"
                        text: qsTr("Version %1").arg(page.shell.version)
                        color: Theme.muted
                        font.pixelSize: Theme.noteText
                    }
                }
            }
            ActionButton {
                objectName: "check_updates_now"
                glyph: "\uE72C"
                text: qsTr("Check for updates")
                enabled: page.updates.can_check
                onClicked: page.updates.check()
            }
            RowLayout {
                visible: outcome.text
                spacing: Theme.gap

                Icon {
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
                ActionButton {
                    objectName: "about_update"
                    visible: page.updates.available
                    primary: true
                    text: qsTr("Update…")
                    onClicked: page.shell.show_update()
                }
                Connections {
                    target: page.updates

                    function onAnnounced(message: string): void {
                        page.Accessible.announce(message);
                    }
                }
            }
            Item {
                Layout.fillHeight: true
            }
            ActionButton {
                objectName: "exit"
                glyph: "\uE7E8"
                text: qsTr("Exit DLX Tray")
                onClicked: page.shell.exit_application()
            }
        }
        Card {
            Layout.fillWidth: true

            Title {
                text: qsTr("Licences")
            }
            License {
                name: "DLX Tray"
                license: "MIT"
            }
            License {
                name: qsTr("Bundled DLX")
                license: "MIT"
            }
            License {
                name: qsTr("Tesseract and its language models")
                license: "Apache 2.0"
            }
            License {
                name: "PDFium"
                license: "BSD-3-Clause, Apache 2.0"
            }
            License {
                name: qsTr("Qt and PySide6")
                license: "LGPLv3"
                fullName: qsTr("GNU Lesser General Public License, version 3")
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: Theme.line
            }
            Title {
                text: qsTr("Diagnostics")
            }
            ThemedText {
                Layout.fillWidth: true
                text: qsTr("Diagnostics contain versions, service states and recent log entries, without your texts or keys.")
                color: Theme.muted
                font.pixelSize: Theme.noteText
                wrapMode: Text.Wrap
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            ActionButton {
                objectName: "copy_diagnostics"
                glyph: "\uE8C8"
                text: qsTr("Copy diagnostics")
                onClicked: page.shell.copy_diagnostics()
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

    component Card: Rectangle {
        default property alias body: column.data

        // Cards beside each other have the same height.
        Layout.fillHeight: true
        implicitHeight: column.implicitHeight + 2 * 22
        radius: Theme.panelRadius
        color: Theme.surface
        border.color: Theme.line

        ColumnLayout {
            id: column
            anchors.fill: parent
            anchors.margins: 22
            spacing: Theme.gapMedium
        }
    }
    component Title: ThemedText {
        font.family: Theme.displayFont
        font.pixelSize: Theme.readingText
        font.weight: Font.DemiBold
        Accessible.role: Accessible.Heading
    }
    component License: RowLayout {
        id: line

        required property string name
        required property string license
        property string fullName

        Layout.fillWidth: true
        spacing: Theme.gap

        ThemedText {
            Layout.fillWidth: true
            text: line.name
            wrapMode: Text.Wrap
            Accessible.role: Accessible.StaticText
            Accessible.name: `${line.name}: ${line.fullName || line.license}`
        }
        ThemedText {
            text: line.license
            color: Theme.muted
            Accessible.ignored: true
        }
    }
}
