import os

def get_project_base_directory(*args):
    PROJECT_BASE = os.path.abspath(
        os.path.join(
            os.path.dirname(os.path.realpath(__file__)),
            os.pardir
        )
    )
    if args:
        return os.path.join(PROJECT_BASE, *args)
    return PROJECT_BASE

if __name__ == "__main__":
    print(get_project_base_directory())