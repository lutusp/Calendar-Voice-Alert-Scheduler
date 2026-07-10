The goal of this project is to create a Web server based alarm program that emits voice announcements.

The web server should be a local python server on a local-network address.

The alarm app should have a modern design web page with a dynamic date and time display at the top of the page, and a list of appointments in a table below the date-time display.

Each appointment can be be either a daily alarm, with a time of day to activate; a repeating weekly alarm with a choice of which days of the week to enable the alarm; a monthly alarm with a choice of days of the month to emit an alarm, or a once alarm, which plays just once, on a provided date and time.

Each appointment should have an entry for a name/description and an entry for a voice announcement.

Because web pages cannot usually play sounds, a notification should alert the user to click the web page to active sound generation. Then voice prompts should be provided by Piper, an open-source voice synthesis library.

The alarms should be preserved in an SQlite3 database. The primary database table will contain alarm definitions.

Such browser-specific options as dark mode should be saved in browser local storage. 

Please place the python scripts in the subdirectory "python_source".

Further details will be provided as the project moves forward.
