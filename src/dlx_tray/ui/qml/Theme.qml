pragma Singleton
import QtQuick

// Design tokens. Other files contain no raw colours, and only sizes that a single component uses.
QtObject {
    property bool dark: Application.styleHints.colorScheme === Qt.Dark
    // A contrast theme of Windows brings its own colours.
    property bool contrast: Application.styleHints.accessibility.contrastPreference === Qt.HighContrast
    readonly property SystemPalette system: SystemPalette {}

    readonly property color canvas: contrast ? system.window : dark ? "#0F1514" : "#F1F4F3"
    readonly property color surface: contrast ? system.window : dark ? "#171F1E" : "#FFFFFF"
    readonly property color sunken: contrast ? system.window : dark ? "#131A19" : "#F6F9F8"
    readonly property color hover: contrast ? system.window : dark ? "#22302D" : "#E1EAE7"
    readonly property color line: contrast ? system.windowText : dark ? "#2B3836" : "#D3DDDA"
    readonly property color control: contrast ? system.windowText : dark ? "#728781" : "#6F827C"
    readonly property color ink: contrast ? system.windowText : dark ? "#E7EFEC" : "#12201D"
    readonly property color muted: contrast ? system.windowText : dark ? "#A2B4AE" : "#4C5F5A"
    readonly property color accent: contrast ? system.highlight : dark ? "#5FE0BC" : "#0B6B58"
    readonly property color accentInk: contrast ? system.highlightedText : dark ? "#08211C" : "#FFFFFF"
    readonly property color accentSoft: contrast ? system.window : dark ? "#1C3F38" : "#D3EAE3"
    readonly property color warn: contrast ? system.windowText : dark ? "#F2C063" : "#8A5300"
    readonly property color warnSoft: contrast ? system.window : dark ? "#372E1E" : "#FBEFD9"
    // The sheet under a translation.
    readonly property color result: contrast ? system.window : dark ? "#16302B" : "#E4F2ED"
    // AI has a tint of its own. The word "AI" always stands beside it.
    readonly property color ai: contrast ? system.highlight : dark ? "#CFA8EA" : "#6A3D87"
    readonly property color aiInk: contrast ? system.highlightedText : dark ? "#23102F" : "#FFFFFF"
    readonly property color aiSoft: contrast ? system.window : dark ? "#40304F" : "#E3D5EC"
    // Stands for the paid key. Words always say the same.
    readonly property color gold: contrast ? system.windowText : dark ? "#E6B873" : "#B07A1E"
    // The sheet under a translation by AI.
    readonly property color aiResult: contrast ? system.window : dark ? "#2A2135" : "#F0E9F4"
    // The sign of AI on the bar.
    readonly property color aiSign: contrast ? system.window : "#E3D5EC"
    readonly property color aiSignInk: contrast ? system.windowText : "#3A1D4D"
    // The ground of a switch with two names, and its chosen part.
    readonly property color groove: contrast ? system.window : dark ? "#171F1E" : "#E3E9E7"
    readonly property color raised: contrast ? system.window : dark ? "#22302D" : "#FFFFFF"
    // The bar with the pages. It is dimmed while another window is in front.
    readonly property color bar: contrast ? system.window : dark ? "#0B2A26" : "#0E3B35"
    readonly property color barInk: contrast ? system.windowText : dark ? "#E7F3EF" : "#FFFFFF"
    readonly property color barMuted: contrast ? system.windowText : dark ? "#A5C2BA" : "#BAD5CD"
    readonly property color barHover: contrast ? system.window : dark ? "#173F39" : "#1C5048"
    readonly property color barMark: contrast ? system.highlight : dark ? "#5FE0BC" : "#7CE8C8"
    readonly property color barMarkInk: contrast ? system.highlightedText : "#08211C"
    readonly property color barAway: contrast ? system.window : dark ? "#12201E" : "#2B4F49"
    readonly property color barAwayInk: contrast ? system.windowText : dark ? "#8FA69F" : "#C9DAD5"
    // The drawings of files, by their kind. Each one also names its kind in letters.
    readonly property var fileInks: ({
            docx: fileInk("#2B5FA8", "#8DB8F2"),
            pptx: fileInk("#A8441C", "#F2A587"),
            xlsx: fileInk("#1F7244", "#7FD6A2"),
            pdf: fileInk("#A32A2A", "#F29C9C"),
            srt: fileInk("#6B4BA3", "#C3ACEE"),
            md: fileInk("#46566B", "#B4C2D4"),
            txt: fileInk("#4C5F5A", "#A9BDB6")
        })
    readonly property var fileGrounds: ({
            docx: fileGround("#E6EEF8", "#1A2533"),
            pptx: fileGround("#FAEBE4", "#33211A"),
            xlsx: fileGround("#E3F2E9", "#17291F"),
            pdf: fileGround("#F9E8E8", "#331D1D"),
            srt: fileGround("#EEE9F7", "#262033"),
            md: fileGround("#EAEEF3", "#1F252D"),
            txt: fileGround("#EBF0EE", "#1D2523")
        })
    function fileInk(light: color, night: color): color {
        return contrast ? system.windowText : dark ? night : light;
    }
    function fileGround(light: color, night: color): color {
        return contrast ? system.window : dark ? night : light;
    }

    readonly property color tip: contrast ? system.window : dark ? "#E7EFEC" : "#12201D"
    readonly property color tipInk: contrast ? system.windowText : dark ? "#12201D" : "#FFFFFF"
    // As in every window of Windows.
    readonly property color closeHover: contrast ? system.highlight : "#C42B1C"
    readonly property color closeInk: contrast ? system.highlightedText : "#FFFFFF"
    // The shade and the frame lie over a picture of the screen, whatever the theme is.
    readonly property color captureShade: "#99000000"
    readonly property color captureFrame: "#4FD8B2"
    readonly property color scrim: dark ? "#99000000" : "#66101820"
    readonly property color danger: contrast ? system.windowText : dark ? "#FF9C93" : "#B3261E"

    // Whether Windows shows animations. Main sets this. Without them everything changes at once.
    property bool animated: false
    readonly property int quick: animated ? 120 : 0
    readonly property int medium: animated ? 160 : 0
    readonly property int slow: animated ? 200 : 0

    // As in Windows, Tab shows the frame of the focused control and a click hides it. Main sets this.
    property bool showsFocus: true

    // A contrast theme has no soft colour, so the current item gets a frame.
    readonly property int currentFrame: contrast ? focusWidth : 0

    // The theme choices show both themes whatever the current one is.
    readonly property color sampleLight: "#F1F4F3"
    readonly property color sampleDark: "#0F1514"
    readonly property color sampleText: "#7D8A99"
    readonly property color sampleAccent: "#2FA98B"

    readonly property int gapSmall: 4
    readonly property int gap: 8
    readonly property int gapMedium: 12
    readonly property int gapLarge: 16
    readonly property int gapHuge: 24
    readonly property int radius: 8
    readonly property int panelRadius: 14
    readonly property int sheetGap: 10
    // The switch and Translate fit side by side in it, in both languages.
    readonly property int leastSheetWidth: 303
    // With notes beside the sheets. A narrower page puts them below.
    readonly property int notesBesideWidth: 2 * leastSheetWidth + sheetGap + gapMedium + 200
    // What the head and the foot of a sheet take.
    readonly property int sheetHead: 56
    // The swap button reaches into the sheet of the result.
    readonly property int resultMargin: 24
    readonly property int focusWidth: 2
    readonly property int controlHeight: 34
    readonly property int barHeight: 48
    readonly property int entryWidth: 39
    readonly property int sideEntryWidth: 38
    // What the sign of AI adds to an entry.
    readonly property int aiSignWidth: 28
    readonly property int windowButtonWidth: 46
    // What stays free in the bar to move the window.
    readonly property int leastFreeWidth: 96
    readonly property int statusHeight: 32
    readonly property int caretWidth: 1
    // How far the line of the cursor reaches over the letters, above and below.
    readonly property int caretOverhang: 3
    // The places of keys on the keyboard, in any layout.
    readonly property int scanCodeR: 0x13
    readonly property int scanCodeL: 0x26
    readonly property int scanCodeS: 0x1F
    readonly property int scanCodeX: 0x2D
    readonly property int scanCodeK: 0x25

    readonly property int smallText: 12
    readonly property int noteText: 13
    readonly property int bodyText: 14
    readonly property int readingText: 18
    // For texts beside a list.
    readonly property int previewText: 16
    readonly property int headingText: 16
    readonly property int titleText: 20
    readonly property real disabledOpacity: 0.5

    function barText(active: bool, current: bool): color {
        return !active ? barAwayInk : current ? barInk : barMuted;
    }

    // Windows 10 has neither of the first fonts.
    readonly property list<string> families: Qt.fontFamilies()
    readonly property string textFont: families.includes("Segoe UI Variable Text") ? "Segoe UI Variable Text" : "Segoe UI"
    readonly property string displayFont: families.includes("Segoe UI Variable Display") ? "Segoe UI Variable Display" : "Segoe UI"
    readonly property string iconFont: families.includes("Segoe Fluent Icons") ? "Segoe Fluent Icons" : "Segoe MDL2 Assets"
}
