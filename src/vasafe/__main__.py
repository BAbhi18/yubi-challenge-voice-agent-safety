from .cli import main

# guard is required on Windows/macOS: worker processes re-import this module
if __name__ == "__main__":
    main()
