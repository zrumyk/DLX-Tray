pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ApplicationWindow {
    id: root

    required property var shell
    property int page: Main.Text
    readonly property QtObject theme: Theme
    readonly property bool narrow: width < Theme.narrowWidth

    enum Page {
        Text,
        Files,
        History,
        Glossaries,
        Settings,
        About
    }

    width: 1100
    height: 700
    minimumWidth: 640
    minimumHeight: 480
    title: "DLX Tray " + shell.version
    color: Theme.canvas
    onClosing: close => close.accepted = shell.close_requested()

    component PageButton: NavButton {
        required property int target

        collapsed: root.narrow
        checked: root.page === target
        onClicked: root.page = target
    }

    FailureDialog {
        shell: root.shell
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        RowLayout {
            Layout.margins: Theme.gapMedium
            Layout.rightMargin: Theme.gapLarge
            spacing: Theme.gapMedium

            ColumnLayout {
                id: rail
                Layout.fillHeight: true
                spacing: 2
                Accessible.role: Accessible.PageTabList
                Accessible.name: qsTr("Pages")

                PageButton {
                    objectName: "nav_text"
                    target: Main.Text
                    glyph: "\uE8D2"
                    text: qsTr("Text")
                }
                PageButton {
                    objectName: "nav_files"
                    target: Main.Files
                    glyph: "\uE8A5"
                    text: qsTr("Files")
                }
                PageButton {
                    objectName: "nav_history"
                    target: Main.History
                    glyph: "\uE81C"
                    text: qsTr("History")
                }
                PageButton {
                    objectName: "nav_glossaries"
                    target: Main.Glossaries
                    glyph: "\uE82D"
                    text: qsTr("Glossaries")
                }
                NavButton {
                    objectName: "nav_ai"
                    collapsed: root.narrow
                    glyph: "\uE945"
                    text: qsTr("AI")
                    badge: qsTr("Coming soon")
                    enabled: false
                }
                Item {
                    Layout.fillHeight: true
                }
                PageButton {
                    objectName: "nav_settings"
                    target: Main.Settings
                    glyph: "\uE713"
                    text: qsTr("Settings")
                }
                PageButton {
                    objectName: "nav_about"
                    target: Main.About
                    glyph: "\uE946"
                    text: qsTr("About")
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: Theme.gapMedium

                LanguageBar {
                    Layout.fillWidth: true
                    visible: root.page === Main.Text || root.page === Main.Files
                    shell: root.shell
                }
                StackLayout {
                    currentIndex: root.page

                    TextPage {
                        shell: root.shell
                    }
                    // The pages replace these items one by one.
                    Item {}
                    Item {}
                    Item {}
                    Item {}
                    AboutPage {
                        shell: root.shell
                    }
                }
            }
        }
        StatusLine {
            Layout.fillWidth: true
            status: root.shell.status_controller
            translation: root.shell.translation_controller
        }
    }
}
