pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Shapes

// A wavy line below every phrase that has a note, or a sign beside its paragraph.
// It lies behind the text and never changes the document or a copy of it.
Item {
    id: marks

    required property TextEdit words
    required property Flickable view
    required property var notes
    // The part of the text for which marks exist. The rest is made when it comes into sight.
    property real from: 0
    property real to: -1
    property var spots: []

    // The last place of a phrase that stands on the line of its first one. It is found by the height,
    // because a line can run from the right to the left.
    function lineEnd(at: int, end: int): int {
        const y = words.positionToRectangle(at).y;
        let last = at;
        let beyond = end + 1;
        while (beyond - last > 1) {
            const middle = Math.floor((last + beyond) / 2);
            if (words.positionToRectangle(middle).y > y)
                beyond = middle;
            else
                last = middle;
        }
        return last;
    }
    // Whether a line runs from the right to the left. A phrase can begin with its last letter, and then the letter
    // before tells it.
    function runsLeft(at: int, first: rect, last: rect): bool {
        if (last.x !== first.x)
            return last.x < first.x;
        const before = at > 0 ? words.positionToRectangle(at - 1) : first;
        return before.y === first.y && before.x !== first.x ? before.x > first.x : first.x > words.width / 2;
    }
    // The words of a phrase line by line.
    function pieces(note: int, start: int, end: int): list<var> {
        const found = [];
        for (let at = start; at < end && found.length < 20; at++) {
            const first = words.positionToRectangle(at);
            // Before the space at the end of a line, or the end of the phrase.
            at = lineEnd(at, end);
            const last = words.positionToRectangle(at);
            // Without a space the last letter reaches the edge, and no place stands behind it.
            if (at < end && words.getText(at, at + 1).trim())
                last.x = runsLeft(at, first, last) ? words.leftPadding : words.width - words.rightPadding;
            if (Math.abs(last.x - first.x) > 1)
                found.push({
                    note,
                    start,
                    line: true,
                    x: Math.min(first.x, last.x),
                    y: first.y,
                    width: Math.abs(last.x - first.x),
                    height: first.height
                });
        }
        return found;
    }
    function place(): void {
        from = Math.max(0, view.contentY - view.height);
        to = view.contentY + 2 * view.height;
        const found = [];
        const signs = new Set();
        for (const mark of notes.marks(words.positionAt(0, from), words.positionAt(words.width, to))) {
            if (mark.end > mark.start) {
                found.push(...pieces(mark.note, mark.start, mark.end));
            } else if (!signs.has(mark.start)) {
                signs.add(mark.start);
                const line = words.positionToRectangle(mark.start);
                found.push({
                    note: mark.note,
                    start: mark.start,
                    line: false,
                    // Beside the beginning of the paragraph.
                    x: line.x > words.width / 2 ? words.width - 18 : 6,
                    y: line.y,
                    width: 12,
                    height: line.height
                });
            }
        }
        spots = found;
    }
    // A scroll or a new width asks many times for one picture.
    function placeSoon(): void {
        if (visible)
            soon.restart();
    }

    onVisibleChanged: placeSoon()
    Component.onCompleted: placeSoon()

    Timer {
        id: soon
        interval: 0
        onTriggered: marks.place()
    }
    Connections {
        target: marks.notes
        function onChanged(): void {
            marks.spots = [];
            marks.placeSoon();
            appear.restart();
        }
    }
    Connections {
        target: marks.words
        function onWidthChanged(): void {
            marks.placeSoon();
        }
        function onContentHeightChanged(): void {
            marks.placeSoon();
        }
    }
    Connections {
        target: marks.view
        function onHeightChanged(): void {
            marks.placeSoon();
        }
        function onContentYChanged(): void {
            const view = marks.view;
            if (view.contentY < marks.from || view.contentY + view.height > marks.to)
                marks.placeSoon();
        }
    }
    // An animator without a duration would leave the marks invisible.
    NumberAnimation {
        id: appear
        target: marks
        property: "opacity"
        from: 0
        to: 1
        duration: Theme.slow
        easing.type: Easing.OutCubic
    }

    Repeater {
        model: marks.spots

        Item {
            id: spot

            required property var modelData
            // One sign stands for all notes about its paragraph.
            readonly property bool chosen: modelData.line ? modelData.note === marks.notes.chosen : modelData.start === marks.notes.chosen_paragraph

            objectName: modelData.line ? "note_line" : "note_sign"
            x: modelData.x
            y: modelData.y
            width: modelData.width
            height: modelData.height

            Rectangle {
                visible: spot.chosen
                anchors.fill: parent
                anchors.margins: -2
                anchors.bottomMargin: -3
                radius: 4
                color: Theme.aiSoft
                border.width: Theme.contrast ? 1 : 0
                border.color: Theme.ai
            }
            Loader {
                active: spot.modelData.line
                y: parent.height - 3
                width: parent.width
                height: 5

                // The curve renderer of Qt 6.12 would lose the line after a scroll.
                sourceComponent: Shape {
                    id: wave
                    clip: true
                    layer.enabled: width > 0
                    layer.samples: 4
                    preferredRendererType: Shape.GeometryRenderer

                    ShapePath {
                        strokeColor: Theme.ai
                        strokeWidth: 1.4
                        fillColor: "transparent"

                        PathPolyline {
                            path: {
                                const points = [Qt.point(0, 2.5)];
                                for (let at = 1.5; at <= wave.width; at += 1.5)
                                    points.push(Qt.point(at, 2.5 + 1.6 * Math.sin(at / 2.2)));
                                return points;
                            }
                        }
                    }
                }
            }
            Rectangle {
                visible: !spot.modelData.line
                anchors.centerIn: parent
                width: 12
                height: 12
                radius: 6
                color: Theme.ai

                Text {
                    anchors.centerIn: parent
                    text: "i"
                    color: Theme.aiInk
                    font.family: Theme.textFont
                    font.pixelSize: 9
                    font.weight: Font.Bold
                }
            }
        }
    }
}
