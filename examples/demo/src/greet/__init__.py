"""A frozen package: `import greet; greet.hello()`."""


def hello(name="world"):
    return "hello, {} (from flash)".format(name)
