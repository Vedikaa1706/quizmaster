
import os
import mysql.connector

try:
    from config import Config
except ImportError:
    Config = None


def get_db_connection():
    host = os.getenv("MYSQL_HOST") or (
        Config.MYSQL_HOST if Config else None
    )
    user = os.getenv("MYSQL_USER") or (
        Config.MYSQL_USER if Config else None
    )
    password = os.getenv("MYSQL_PASSWORD") or (
        Config.MYSQL_PASSWORD if Config else None
    )
    database = os.getenv("MYSQL_DATABASE") or (
        Config.MYSQL_DATABASE if Config else None
    )
    port = int(os.getenv("MYSQL_PORT") or (
        Config.MYSQL_PORT if Config else 3306
    ))
    ssl_ca = os.getenv("MYSQL_SSL_CA") or (
        Config.MYSQL_SSL_CA if Config else None
    )

    if not all([host, user, password, database]):
        raise ValueError("Database environment variables are missing.")

    connection_config = {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "database": database,
        "use_pure": True
    }

    if ssl_ca:
        if not os.path.isabs(ssl_ca):
            ssl_ca = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                ssl_ca
            )

        connection_config.update({
            "ssl_ca": ssl_ca,
            "ssl_verify_cert": True,
            "ssl_verify_identity": True
        })

    return mysql.connector.connect(**connection_config)
