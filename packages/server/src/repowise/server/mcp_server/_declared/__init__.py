"""What ``tools/list`` says about the default tools, without what answers them.

One module per tool, named after the module that answers it. Listing a tool
needs its signature and docstring only, and importing its analysis code took
most of a server's start. So these modules import nothing heavy, and each tool
imports the code that answers it when it is called.

The signature is repeated on the answering function, which the CLI and other
callers use directly. ``test_declared_tools.py`` fails when the two differ.
"""
