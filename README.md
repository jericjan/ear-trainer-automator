# ear-trainer-automator

Uses scrcpy to automate a certain ear trainer app. 

# How to use
1. Install `uv` and Python 3.9
2. Run scrcpy to mirror your phone
3. Open the ear trainer app and enter Free Play mode
4. cd into the directory and run `uv run main.py`
5. With SETUP_MODE as True, you'll enter the setup menu. Just make sure everything is aligned.
   1. If you want to save these changes, just edit `main.py`'s constants at the top of the file (I'm too lazy lmao)
   2. There's 4 things to change:
      1. circle of 5ths - just make sure it lines up with the app's circle of 5ths
      2. Decrease Octave - line it up with the `-` symbol on the bottom
      3. Increase Octave - line it up with the `+` symbol on the bottoom
      4. Octave box - that's the one between the two buttons mentioned above.
         1. In here, make sure the 3 octaves are captured. You only need to do this once. It should create a `static` folder in the root directory
   3. Finally, there's the Tests tab where you can test if the octave buttons and the circle of 5ths button placements work.   
6. Once you're done with the setup, you can select what notes you want to practice, then press GO
7. Z if you got it correct. X if not. Q to quit the test.