from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from app import create_app

app = create_app()


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0")
