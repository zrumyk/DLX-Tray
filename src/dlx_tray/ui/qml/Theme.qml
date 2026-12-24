pragma Singleton
import QtQuick

// Design tokens. Other files contain no raw colours, and only sizes that a single component uses.
QtObject {
    property bool dark: Application.styleHints.colorScheme === Qt.Dark
    // A contrast theme of Windows brings its own colours.
    property bool contrast: Application.styleHints.accessibility.contrastPreference === Qt.HighContrast
    readonly property SystemPalette system: SystemPalette {}

    readonly property color canvas: contrast ? system.window : dark ? "#131A24" : "#EDF1F4"
    readonly property color surface: contrast ? system.window : dark ? "#1B2430" : "#FFFFFF"
    readonly property color sunken: contrast ? system.window : dark ? "#161E28" : "#F6F8FA"
    readonly property color hover: contrast ? system.window : dark ? "#263241" : "#E2E8ED"
    readonly property color line: contrast ? system.windowText : dark ? "#303D4D" : "#D3DBE2"
    readonly property color control: contrast ? system.windowText : dark ? "#71839A" : "#7D8A99"
    readonly property color ink: contrast ? system.windowText : dark ? "#E8EDF3" : "#16202E"
    readonly property color muted: contrast ? system.windowText : dark ? "#A3B1C2" : "#526173"
    readonly property color accent: contrast ? system.highlight : dark ? "#4FD8B2" : "#0B7560"
    readonly property color accentInk: contrast ? system.highlightedText : dark ? "#0B1F1A" : "#FFFFFF"
    readonly property color accentSoft: contrast ? system.window : dark ? "#1D3B39" : "#D8EFE9"
    readonly property color warn: contrast ? system.windowText : dark ? "#F2C063" : "#8A5300"
    readonly property color warnSoft: contrast ? system.window : dark ? "#3A3021" : "#FBEFD9"
    // The shade and the frame lie over a picture of the screen, whatever the theme is.
    readonly property color captureShade: "#99000000"
    readonly property color captureFrame: "#4FD8B2"
    readonly property color scrim: dark ? "#99000000" : "#66101820"
    readonly property color danger: contrast ? system.windowText : dark ? "#FF9C93" : "#B3261E"

    // As in Windows, Tab shows the frame of the focused control and a click hides it. Main sets this.
    property bool showsFocus: true

    // A contrast theme has no soft colour, so the current item gets a frame.
    readonly property int currentFrame: contrast ? focusWidth : 0

    // The theme choices show both themes whatever the current one is.
    readonly property color sampleLight: "#EDF1F4"
    readonly property color sampleDark: "#131A24"
    readonly property color sampleText: "#7D8A99"
    readonly property color sampleAccent: "#2FA98B"

    readonly property int gapSmall: 4
    readonly property int gap: 8
    readonly property int gapMedium: 12
    readonly property int gapLarge: 16
    readonly property int gapHuge: 24
    readonly property int radius: 6
    readonly property int panelRadius: 8
    readonly property int focusWidth: 2
    readonly property int controlHeight: 34
    readonly property int railItemHeight: 40
    readonly property int railWidth: 184
    readonly property int railCollapsedWidth: 44
    readonly property int statusHeight: 32
    // The places of two keys on the keyboard, in any layout.
    readonly property int scanCodeR: 0x13
    readonly property int scanCodeL: 0x26
    // Below this width the rail shows only icons.
    readonly property int narrowWidth: 900

    readonly property int smallText: 12
    readonly property int noteText: 13
    readonly property int bodyText: 14
    readonly property int readingText: 16
    readonly property int headingText: 16
    readonly property int titleText: 20
    readonly property real disabledOpacity: 0.5

    // Windows 10 has neither of the first fonts.
    readonly property list<string> families: Qt.fontFamilies()
    readonly property string textFont: families.includes("Segoe UI Variable Text") ? "Segoe UI Variable Text" : "Segoe UI"
    readonly property string iconFont: families.includes("Segoe Fluent Icons") ? "Segoe Fluent Icons" : "Segoe MDL2 Assets"
}
