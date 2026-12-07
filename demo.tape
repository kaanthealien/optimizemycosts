Output assets/demo.gif

Set Shell "bash"
Set FontFamily "DejaVu Sans Mono"
Set FontSize 12
Set Width 1550
Set Height 1120
Set Padding 20
Set Theme "Catppuccin Mocha"
Set WindowBar Colorful

Hide
Type "export PS1='$ ' && source .venv/bin/activate && clear"
Enter
Sleep 500ms
Show

Sleep 1s
Type "optimizemycosts estimate examples/ --offline"
Sleep 500ms
Enter

Sleep 9s
