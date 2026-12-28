pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

ApplicationWindow {
    id: root

    required property var shell
    property int page: Main.Text
    readonly property QtObject theme: Theme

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
    // Tooltips follow the theme of the app, which can differ from the one of Windows.
    palette.toolTipBase: Theme.tip
    palette.toolTipText: Theme.tipInk
    palette.dark: Theme.contrast ? Theme.ink : Theme.tip
    onPageChanged: {
        const holder = pages.children[page] as LazyPage;
        if (holder)
            holder.active = true;
        if (page === Main.Text || page === Main.Files)
            shell.show_file(page === Main.Files);
        else if (page === Main.Images)
            shell.show_neither();
        shell.history_page.show(page === Main.History);
        shell.saved_page.show(page === Main.Saved);
        shell.glossaries_page.show(page === Main.Glossaries);
        shell.settings_page.show(page === Main.Settings);
    }

    // Most starts never need these pages, so each one is created with its first visit.
    component LazyPage: Loader {
        active: false
    }

    function open(target: int): void {
        if (page !== Main.Settings || target === page || shell.leave_settings(target))
            page = target;
    }
    // For a page that no click on its entry opened. Otherwise keys would still reach the hidden text.
    function show(target: int): void {
        page = target;
        if (target === Main.Text)
            text.takeFocus();
        else
            bar.takeFocus();
    }
    onClosing: close => close.accepted = shell.close_requested()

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
                root.show(Main.Settings);
            } else if (name === "files") {
                root.show(Main.Files);
            } else if (name === "images") {
                root.page = Main.Images;
                images.content.takeFocus();
            }
        }
        function onSettings_left(target: int): void {
            root.show(target);
        }
    }
    Binding {
        target: Theme
        property: "showsFocus"
        value: root.shell.focus_frames.shown
    }
    Binding {
        target: Theme
        property: "animated"
        value: root.shell.animated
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
        objectName: "update_dialog"
        // The engine remembers a file that failed, so each new try has its own address.
        property int attempt: 0
        anchors.fill: parent
    }
    Connections {
        target: root.shell.update_controller
        function onChanged(): void {
            if (root.shell.update_controller.stage && !updateDialog.source.toString())
                updateDialog.setSource("UpdateDialog.qml" + (updateDialog.attempt ? "?" + updateDialog.attempt : ""), {
                    parent: updateDialog,
                    shell: root.shell
                });
        }
    }
    Loader {
        id: backupDialog
        anchors.fill: parent
    }
    Connections {
        target: root.shell.backup_controller
        function onChanged(): void {
            if (root.shell.backup_controller.stage && !backupDialog.source.toString())
                backupDialog.setSource("BackupDialog.qml", {
                    parent: backupDialog,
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
        enabled: {
            const translation = root.shell.translation_controller;
            const queue = root.shell.file_controller.file_queue;
            if (root.shell.dialog_open)
                return false;
            if (root.page === Main.Files && queue.active)
                return translation.can_start && queue.waiting > 0;
            return (root.page === Main.Text || root.page === Main.Files) && translation.can_translate;
        }
        onActivated: root.shell.translate()
    }
    Instantiator {
        model: [Main.Text, Main.Files, Main.Images, Main.History, Main.Saved, Main.Glossaries]
        delegate: Shortcut {
            required property int modelData

            sequence: "Ctrl+" + (modelData + 1)
            enabled: !root.shell.dialog_open
            onActivated: {
                const before = root.page;
                root.open(modelData);
                if (root.page !== before)
                    root.show(root.page);
            }
        }
    }
    DropArea {
        id: drop
        objectName: "file_drop"
        property int count: 1
        anchors.fill: parent
        onEntered: drag => {
            count = drag.urls.length;
            drag.accepted = (drag.supportedActions & Qt.CopyAction) && root.shell.can_drop(drag.urls);
        }
        onDropped: drop => {
            if (!root.shell.can_drop(drop.urls))
                return;
            if (root.shell.are_images(drop.urls)) {
                root.shell.open_images(drop.urls);
            } else {
                root.show(Main.Files);
                root.shell.open_files(drop.urls);
            }
            drop.accept(Qt.CopyAction);
        }
    }
    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        WindowBar {
            id: bar
            objectName: "window_bar"
            Layout.fillWidth: true
            shell: root.shell
            page: root.page
            onOpened: target => root.open(target)
        }
        // The AI tools and the notes can need more height than a small window has.
        Flickable {
            id: view
            objectName: "page_view"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: Theme.gapMedium
            Layout.bottomMargin: Theme.gapSmall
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
                spacing: Theme.sheetGap

                readonly property real choices: aiRow.visible ? aiRow.implicitHeight + spacing : 0
                readonly property real needed: {
                    if (root.page === Main.Images)
                        return choices + (images.content?.neededHeight ?? 0);
                    if (root.page !== Main.Text && root.page !== Main.Files)
                        return 0;
                    const page = root.page === Main.Text ? text.neededHeight : files.neededHeight;
                    return choices + page;
                }

                AiRow {
                    id: aiRow
                    Layout.fillWidth: true
                    visible: tools.offered && [Main.Text, Main.Files, Main.Images].includes(root.page)
                    tools: root.shell.ai_tools
                    prices: root.shell.ai_prices
                }
                StackLayout {
                    id: pages
                    currentIndex: root.page
                    // The old page goes at once, and the new one appears.
                    onCurrentIndexChanged: if (Theme.animated) appear.restart()

                    OpacityAnimator on opacity {
                        id: appear
                        running: false
                        from: 0
                        to: 1
                        duration: Theme.quick
                        easing.type: Easing.OutCubic
                    }

                    TextPage {
                        id: text
                        shell: root.shell
                        onGlossariesRequested: root.show(Main.Glossaries)
                    }
                    FilesPage {
                        id: files
                        shell: root.shell
                        dropping: drop.containsDrag
                        dropped: drop.count
                        onOpening: root.page = Main.Files
                        onGlossariesRequested: root.show(Main.Glossaries)
                    }
                    LazyPage {
                        id: images

                        readonly property ImagesPage content: item as ImagesPage

                        sourceComponent: ImagesPage {
                            shell: root.shell
                            dropping: drop.containsDrag
                            onGlossariesRequested: root.show(Main.Glossaries)
                        }
                        onLoaded: root.shell.attach_images()
                    }
                    LazyPage {
                        sourceComponent: HistoryPage {
                            shell: root.shell
                            onTextRequested: root.show(Main.Text)
                            onSettingsRequested: root.show(Main.Settings)
                        }
                        onLoaded: root.shell.attach_history()
                    }
                    LazyPage {
                        sourceComponent: SavedPage {
                            shell: root.shell
                            onTextRequested: root.show(Main.Text)
                        }
                        onLoaded: root.shell.attach_saved()
                    }
                    LazyPage {
                        sourceComponent: GlossariesPage {
                            shell: root.shell
                        }
                    }
                    LazyPage {
                        sourceComponent: SettingsPage {
                            shell: root.shell
                        }
                    }
                    LazyPage {
                        sourceComponent: AboutPage {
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
