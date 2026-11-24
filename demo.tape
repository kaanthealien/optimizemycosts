Output assets/demo.gif

Set Shell "bash"
Set FontFamily "DejaVu Sans Mono"
Set FontSize 13
Set Width 1400
Set Height 720
Set Padding 20
Set Theme "Catppuccin Mocha"
Set WindowBar Colorful

Hide
Type "export PS1='$ ' && source .venv/bin/activate && clear"
Enter
Sleep 500ms
Show

Sleep 1s
Type "optimizemycosts scan --pricing-source public examples/demo.tf"
Sleep 500ms
Enter

Sleep 9s
