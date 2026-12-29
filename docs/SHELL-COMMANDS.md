# Running a program from G-code (optional)

`gcode_shell_command` lets a macro start a program or script on the computer
that runs Klipper, for example to switch a smart plug or copy a file.

**You have to add your own commands; none of them is there to start with.** On
a Creality Hi that runs Klipper itself there is one fixed command,
`back_to_stock`, for the `BACK_TO_STOCK` macro. It restarts the printer on
Creality's firmware, does nothing else whatever is put after it, and refuses
while a print is running. Everywhere else the feature is off.

## Read this before you turn it on

**Anyone who can send G-code to your printer can run every script you list.**
That means:

- anyone on your network who can open the web page or the printer's API
- any G-code file you print, including one somebody else made: the command
  can sit anywhere in the file
- they can also choose what goes after `PARAMS=`

The script runs as the same user as Klipper and can do whatever that user can.
On many set-ups that user may run commands as root.

So:

- list only scripts you wrote or have read
- make the script ignore its parameters, or check them strictly
- never list a shell itself (`command: sh`), because then `PARAMS=` can run
  anything at all
- do not use it on a printer that can be reached from the internet

Leaving it off does not make the printer's web page safe for strangers.
Anyone who can edit the config files can add a section too. Keep the printer
on a network you trust either way.

## Setting one up

```ini
[gcode_shell_command lights_off]
command: sh /home/me/scripts/lights_off.sh
timeout: 5
verbose: True
```

- `command`: the program to run, with its fixed arguments
- `timeout`: seconds before it is stopped, 2 if not given
- `verbose`: show its output in the console, on if not given

Restart Klipper, then run it from the console or a macro:

```
RUN_SHELL_COMMAND CMD=lights_off
```

The G-code that called it waits until the program ends or its time is up. Do
not call a slow program during a print: the printer can run out of moves and
stop for that time.

To turn it off again, delete the section and restart Klipper.

Written by Eric Callahan (Arksine) and kept up by the KIAUH and Kalico
projects.
