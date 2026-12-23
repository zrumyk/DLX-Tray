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
        Images,
        History,
        Saved,
        Glossaries,
        Settings,
        About
    }

    width: 1100
    height: 700
    minimumWidth: 640
    minimumHeight: 480
    title: (shell.file_controller.file_name ? shell.file_controller.file_name + " — " : "") + "DLX Tray " + shell.version
    color: Theme.canvas
    onPageChanged: {
        if (page === Main.Images)
            images.active = true;
        if (page === Main.Text || page === Main.Files)
            shell.show_file(page === Main.Files);
        shell.history_page.show(page === Main.History);
        shell.saved_page.show(page === Main.Saved);
        shell.glossaries_page.show(page === Main.Glossaries);
        shell.settings_page.show(page === Main.Settings);
    }

    function open(target: int): void {
        if (page !== Main.Settings || target === page || shell.leave_settings(target))
            page = target;
    }
    onClosing: close => close.accepted = shell.close_requested()

    component PageButton: NavButton {
        required property int target

        collapsed: root.narrow
        checked: root.page === target
        onClicked: root.open(target)
    }

    Connections {
        target: root.shell
        function onPage_requested(name: string): void {
            if (name === "text") {
                root.page = Main.Text;
                text.takeFocus();
            } else if (name === "translate") {
                root.page = Main.Text;
                text.focusTranslate();
            } else if (name === "settings") {
                root.page = Main.Settings;
            } else if (name === "files") {
                root.page = Main.Files;
            } else if (name === "images") {
                root.page = Main.Images;
                images.content.takeFocus();
            }
        }
        function onSettings_left(target: int): void {
            root.page = target;
        }
    }
    Binding {
        target: Theme
        property: "showsFocus"
        value: root.shell.focus_frames.shown
    }
    onActiveFocusItemChanged: if (activeFocusItem) view.reveal(activeFocusItem)

    FailureDialog {
        shell: root.shell
    }
    TermReviewDialog {
        shell: root.shell
    }
    SaveTermsDialog {
        shell: root.shell
    }
    GlossaryDialog {
        shell: root.shell
    }
    // Most starts never need it, so it is compiled and created with the first offer.
    Loader {
        id: updateDialog
        anchors.fill: parent
    }
    Connections {
        target: root.shell.update_controller
        function onChanged(): void {
            if (root.shell.update_controller.stage && !updateDialog.source.toString())
                updateDialog.setSource("UpdateDialog.qml", {
                    parent: updateDialog,
                    shell: root.shell
                });
        }
    }
    QuestionDialog {
        shell: root.shell
    }
    // The window is invisible for a moment before a capture starts.
    Shortcut {
        sequences: [StandardKey.Cancel]
        enabled: root.shell.capture_waits
        onActivated: root.shell.cancel_capture()
    }
    // Both pages with texts translate with the same keys.
    Shortcut {
        sequences: ["Ctrl+Return", "Ctrl+Enter"]
        autoRepeat: false
        enabled: (root.page === Main.Text || root.page === Main.Files) && root.shell.translation_controller.can_translate && !root.shell.dialog_open
        onActivated: root.shell.translate()
    }
    DropArea {
        objectName: "file_drop"
        anchors.fill: parent
        onEntered: drag => drag.accepted = (drag.supportedActions & Qt.CopyAction) && root.shell.can_drop(drag.urls)
        onDropped: drop => {
            if (!root.shell.can_drop(drop.urls))
                return;
            if (root.shell.are_images(drop.urls)) {
                root.shell.open_images(drop.urls);
            } else {
                root.page = Main.Files;
                root.shell.open_file(drop.urls[0]);
            }
            drop.accept(Qt.CopyAction);
        }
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
                    objectName: "nav_images"
                    target: Main.Images
                    glyph: "\uEB9F"
                    text: qsTr("Images")
                }
                PageButton {
                    objectName: "nav_history"
                    target: Main.History
                    glyph: "\uE81C"
                    text: qsTr("History")
                }
                PageButton {
                    objectName: "nav_saved"
                    target: Main.Saved
                    glyph: "\uE734"
                    text: qsTr("Saved")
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
                    badge: !tools.available ? qsTr("Coming soon") : tools.ai_mode ? qsTr("On") : qsTr("Off")
                    enabled: tools.available && tools.can_change
                    // It switches a mode and opens no page.
                    Accessible.role: Accessible.Button
                    onClicked: tools.set_ai_mode(!tools.ai_mode)

                    readonly property var tools: root.shell.ai_tools
                }
                Item {
                    Layout.fillHeight: true
                }
                NavButton {
                    objectName: "nav_update"
                    visible: version
                    collapsed: root.narrow
                    highlighted: true
                    glyph: "\uE896"
                    text: qsTr("%1 available").arg(version)
                    // It opens a dialog and no page.
                    Accessible.role: Accessible.Button
                    onClicked: root.shell.show_update()

                    readonly property string version: root.shell.update_controller.available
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
            // The AI tools and the notes can need more height than a small window has.
            Flickable {
                id: view
                objectName: "page_view"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: contentHeight > height
                interactive: contentHeight > height
                boundsBehavior: Flickable.StopAtBounds
                contentHeight: sheet.height
                ScrollBar.vertical: ScrollBar {
                    Accessible.name: qsTr("Page")
                }

                function reveal(item: Item): void {
                    let target = null;
                    for (let parent = item; parent; parent = parent.parent) {
                        if (parent === sheet)
                            break;
                        // A text scrolls inside its own view.
                        if (!target || parent instanceof Flickable)
                            target = parent;
                        if (!parent.parent)
                            return;
                    }
                    if (!target || contentHeight <= height)
                        return;
                    const top = target.mapToItem(sheet, 0, 0).y;
                    if (top < contentY)
                        contentY = top;
                    else if (top + target.height > contentY + height)
                        contentY = Math.min(top, top + target.height - height);
                }

                ColumnLayout {
                    id: sheet
                    width: view.width
                    height: Math.max(view.height, needed)
                    spacing: Theme.gapMedium

                    readonly property real needed: {
                        if (root.page === Main.Images)
                            return images.content?.neededHeight ?? 0;
                        if (!languages.visible)
                            return 0;
                        const tools = aiTools.visible ? aiTools.implicitHeight + spacing : 0;
                        const page = root.page === Main.Text ? text.neededHeight : files.neededHeight;
                        return languages.implicitHeight + spacing + tools + page;
                    }

                    LanguageBar {
                        id: languages
                        Layout.fillWidth: true
                        visible: root.page === Main.Text || root.page === Main.Files
                        shell: root.shell
                    }
                    AiToolsPanel {
                        id: aiTools
                        Layout.fillWidth: true
                        visible: tools.ai_mode && (root.page === Main.Text || root.page === Main.Files)
                        tools: root.shell.ai_tools
                        onGlossaryRequested: root.open(Main.Glossaries)
                    }
                    StackLayout {
                        currentIndex: root.page

                        TextPage {
                            id: text
                            shell: root.shell
                        }
                        FilesPage {
                            id: files
                            shell: root.shell
                            onOpening: root.page = Main.Files
                        }
                        // Most starts never need it, so it is created with the first visit.
                        Loader {
                            id: images

                            readonly property ImagesPage content: item as ImagesPage

                            active: false
                            sourceComponent: ImagesPage {
                                shell: root.shell
                            }
                            onLoaded: root.shell.attach_images()
                        }
                        HistoryPage {
                            shell: root.shell
                        }
                        SavedPage {
                            shell: root.shell
                        }
                        GlossariesPage {
                            shell: root.shell
                        }
                        SettingsPage {
                            shell: root.shell
                        }
                        AboutPage {
                            shell: root.shell
                        }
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
