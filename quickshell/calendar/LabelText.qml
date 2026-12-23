import QtQuick

Text {
    readonly property Theme theme: Theme {}
    color: theme.ink
    font.family: theme.face
    font.pixelSize: theme.body
    textFormat: Text.PlainText
    elide: Text.ElideRight
    verticalAlignment: Text.AlignVCenter
}
