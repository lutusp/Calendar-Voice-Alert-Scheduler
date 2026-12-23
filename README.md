<h1><center>Calendar Alert Scheduler</center></h1>

Note: Much detail and debugging work on this project is being carried out by [DSH](https://www.deepseek.com/en/harness/). This was originally a task assigned to Claude, but after Claude began to refuse instructions without justification, I purged it from this and all other projects.

This is an event database, Web server, and scheduler / alert notification tool using high quality voice synthesis:

* A local-network Web server shows a table of appointments/alerts.
* The system supports any number of local-network clients (Web browsers).
* Each client can add/remove/edit appointments.
* The voice synthesizer is [Piper](https://github.com/OHF-Voice/piper1-gpl), an excellent, open-source tool for natural voice narration.
* The system supports different kinds of voice alerts:
  * **Daily**: alerts each day at a specified time.
  * **Weekly**: alerts on specified days of the week at an alert time.
  * **Monthly**: alerts on specified days of the month at an alert time.
  * **Once**: alerts just once, at a specified date and time.
  * **Timer**: A countdown-style timer that alerts after s specified delay time.

Details:
* The **Daily** alert record consists of an identifying name, an alert phrase to be spoken, a number of alert repetitions, a time of day for activation, and an "activate" checkbox. This alert activates every day at the programmed time.
* The **Weekly** alert record includes a days-of-the-week selector for alert activation -- any combination of weekdays. This alert activates on each of the selected days of the week.
* The **Monthly** alert record includes a days-of-the-month selector -- any combination of month days. This alert activates on each of the selected days of the month.
* The **Once** alert includes a calendar date for activation. It activates once, at the specified date and time.
* The **Timer** alert is the modern equivalent of an egg timer that activates after a specified time delay.

Installation (Linux environment assumed):
* Download and unzip the project archive.
* In the project root directory, run this command:
```bash
       python -m pip install -r requirements.txt
```
* The requirements.txt file includes a note about an assumed/expected system package named "aplay" that pip cannot install, but is installable this way:
    * Ubuntu/Debian:
    ```bash
         sudo apt update && sudo apt install alsa-utils
    ```
    * Fedora/Red Hat:
    ```bash
         sudo dnf install alsa-utils
    ```
First Run:
* In a typical Linux environment, in a file explorer, to launch the web server you should be able to click the shell script named "server_launcher_clickable.sh". 
* If this slick automated approach fails, from a terminal located at the project root directory, do this instead:
    ```bash
         python python_source/main.py
    ```
* Either of these approaches should track the server's activities in the terminal.
* Now launch a browser and navigate to localhost, port 8091 ([link](http://localhost:8091)).
* Some of you may know that a modern browser won't play sound before some kind of engagement with the user. This is meant to thwart advertisers, who would prefer it if they could be in your ears as well as in your face, with no action on your part.
* To enable this program's sound output, click (tablet: touch) the browser display.
* The touch/click action will produce the first voice synthesis, saying "Sound enabled." This confirms that the installation was successful.
* This sound activation action remains effective as long as the browser shows the alarm server page, even if it's hidden by other content. But each time you access the alarm server with a new browser tab, this activation is required.
* In a browser with multiple tabs open, the voice alerts will play even when the server page is not being viewed.
* One more detail. If no browsers are accessing the server, such that the voice alerts might be lost, this program will play the alerts through the host machine's sound system. This only happens if no browsers are accessing the server page.
* The pictures directory in this archive shows some browser displays at different program states.

Creating An Alarm:
* Familiarize yourself with the program. Start by creating an example alarm:
  * Click the button titled "Add Alarm" at the upper right.
  * Provide enough information to trigger an alarm. For this example enter a name, a voice announcement and a time of day for the alarm to sound.
  * For this experiment set the time of day to a minute or more past the current time.
  * Click "Save Alarm".
  * When the alarm time arrives, your browser will speak the voice announcement text you provided.
* To choose an alarm type other than "Daily," select the desired alarm type from the "Alarm Type" dropdown list.
* The other alarm types work in much the same way, but require additional data:
  * The Weekly alarm needs to be told which days of the week to activate the alarm.
  * The Monthly alarm needs to know which days of the month to activate the alarm.
  * The "Once" alarm needs a calendar date on which the alarm will activate, just once.
* Each entry in the alarm table includes three clickable controls at the right, whose purpose should be self-explanatory:
  * 🖊️ Edit this alarm.
  * 📤 Duplicate this alarm.
  * 🗑️ Delete this alarm.

Local Network Issues
  * Typically, a single local-network machine hosts this program, which provides a Web server for the local network with an access address of http://(machine IP):8091 .
  * A typical local-network problem is that the machines don't know the IP addresses of the other machines.
  * A classic remedy is to program the local-network router to recognize and process access URLS that include machine names. But this requires substantial network/router knowledge.
  * Another, simpler remedy is to install a Zeroconf (zero configuration) server. 
  * On Linux, do this:
     * Debian/Ubuntu:
         ```bash
            sudo apt -y install avahi-daemon avahi-discover libnss-mdns
         ```
     * Fedora/Red Hat:
         ```bash
            sudo dnf install avahi avahi-tools nss-mdns
         ``` 
  * Once installed, activate this way:
      ```bash
            sudo systemctl enable --now avahi-daemon.service
      ``` 
  * This should get you started. There's more detail to this topic online, but at the end of the process, you can refer to machines on your local network using this syntax:

      <blockquote style="color:#00ffff;padding-left:80px;">http://machinename.local:8091</blockquote>

    Port "8091" is this program's default port.

Programming Notes

* First, if for some reason server port 8091 isn't acceptable, change the port number in "server.py", line 35, LISTEN_PORT. Then restart the server.
* The code for this project was written in Python and relied *very much* on vibe coding (tool: Claude Code). I included the Claude Code project records/archives, so others can add to / modify this project without being obliged to educate Claude before commencing useful work.
* I don't buy tokens from Anthropic, instead I run a local system with an RTX 4090 (24GB VRAM) and use llama-server providing content from a number of local LLMs, most especially unsloth/Qwen3.6-35B-A3b-MTP-GGUF, but others as well.
* One more thing. If you use Ollama instead of llama-server, on a similarly equipped system you won't be able to use the above-described LLM at more than a snail's pace, because of Ollama's notorious waste of resources.
* Many users report that using llama-server, instead of Ollama, doubles the speed of AI activities. I concur with that.
* Did I mention that Ollama is a wrapper around llama-server -- that Ollama depends on llama-server internally?
* One more thing. The above-described application doesn't require an AI engine -- in spite of the fact that it creates nice voices, it's not a resource hog. Code development may need an LLM, but the resulting program doesn't use or need it.
