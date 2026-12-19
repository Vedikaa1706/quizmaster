
import re
import mysql.connector
from flask import Flask, render_template, request, redirect, url_for, flash, session
from werkzeug.security import generate_password_hash, check_password_hash
from db import get_db_connection
from config import Config


app = Flask(__name__)
app.config.from_object(Config)


# HOME PAGE
@app.route('/')
def home():

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    # Get categories and quiz counts
    cursor.execute("""
        SELECT c.category_id, c.category_name,
        COUNT(q.quiz_id) AS quiz_count
        FROM categories c
        LEFT JOIN quizzes q
        ON c.category_id = q.category_id
        AND q.is_active = TRUE
        GROUP BY c.category_id, c.category_name
    """)

    categories = cursor.fetchall()

    # Default statistics
    stats = {
        'quizzes_completed': 0,
        'average_score': 0,
        'questions_answered': 0,
        'learning_progress': 0
    }

    # Statistics for logged-in users
    if session.get('user_id'):

        user_id = session['user_id']

        cursor.execute("""
            SELECT
                COUNT(*) AS quizzes_completed,
                COALESCE(
                    AVG(
                        CASE
                            WHEN total_questions > 0
                            THEN (score / total_questions) * 100
                        END
                    ), 0
                ) AS average_score
            FROM attempts
            WHERE user_id = %s
            AND completed_at IS NOT NULL
        """, (user_id,))

        quiz_stats = cursor.fetchone()

        cursor.execute("""
            SELECT
                COUNT(*) AS questions_answered,
                COALESCE(SUM(aa.is_correct), 0) AS correct_answers
            FROM attempt_answers aa
            INNER JOIN attempts a
            ON aa.attempt_id = a.attempt_id
            WHERE a.user_id = %s
            AND a.completed_at IS NOT NULL
        """, (user_id,))

        answer_stats = cursor.fetchone()

        stats['quizzes_completed'] = quiz_stats['quizzes_completed']
        stats['average_score'] = round(
            float(quiz_stats['average_score']), 1
        )
        stats['questions_answered'] = answer_stats['questions_answered']

        if stats['questions_answered'] > 0:
            stats['learning_progress'] = round(
                (answer_stats['correct_answers'] /
                 stats['questions_answered']) * 100, 1
            )


    # Get recent quiz activity
    recent_activity = []

    if session.get('user_id'):
        cursor.execute("""
            SELECT
                q.title,
                a.score,
                a.total_questions,
                a.completed_at,
                a.started_at
            FROM attempts a
            JOIN quizzes q ON a.quiz_id = q.quiz_id
            WHERE a.user_id = %s
            ORDER BY a.started_at DESC
            LIMIT 3
        """, (session['user_id'],))

        recent_activity = cursor.fetchall()
    # Get quizzes completed this week
    cursor.execute("""
        SELECT COUNT(*) AS weekly_completed
        FROM attempts
        WHERE user_id = %s
        AND completed_at >= DATE_SUB(CURDATE(), INTERVAL WEEKDAY(CURDATE()) DAY)
        AND completed_at < DATE_ADD(
            DATE_SUB(CURDATE(), INTERVAL WEEKDAY(CURDATE()) DAY),
            INTERVAL 7 DAY
        )
    """, (session.get('user_id'),)) if session.get('user_id') else None

    weekly_completed = cursor.fetchone()['weekly_completed'] if session.get('user_id') else 0
    cursor.close()
    connection.close()

    return render_template(
        'index.html',
        categories=categories,
        stats=stats,
        recent_activity=recent_activity,
        weekly_completed=weekly_completed
    )


# QUIZ LIST PAGE
@app.route('/quizzes')
def quizzes():

    category_id = request.args.get('category_id')

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if category_id:

        cursor.execute("""
            SELECT q.quiz_id, q.title, q.description,
                   q.difficulty, q.duration, c.category_name
            FROM quizzes q
            LEFT JOIN categories c
            ON q.category_id = c.category_id
            WHERE q.is_active = 1 AND q.category_id = %s
            ORDER BY q.quiz_id DESC
        """, (category_id,))

    else:

        cursor.execute("""
            SELECT q.quiz_id, q.title, q.description,
                   q.difficulty, q.duration, c.category_name
            FROM quizzes q
            LEFT JOIN categories c
            ON q.category_id = c.category_id
            WHERE q.is_active = 1
            ORDER BY q.quiz_id DESC
        """)

    all_quizzes = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template('quizzes.html', quizzes=all_quizzes)



# START QUIZ
@app.route('/start_quiz/<int:quiz_id>')
def start_quiz(quiz_id):

    if not session.get('user_id'):
        return redirect(url_for('login'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    # Get quiz details
    cursor.execute("""
        SELECT * FROM quizzes
        WHERE quiz_id = %s AND is_active = 1
    """, (quiz_id,))

    quiz = cursor.fetchone()

    if not quiz:
        cursor.close()
        connection.close()
        return redirect(url_for('quizzes'))

    # Get questions
    cursor.execute("""
        SELECT * FROM questions
        WHERE quiz_id = %s
    """, (quiz_id,))

    questions = cursor.fetchall()

    if not questions:
        cursor.close()
        connection.close()
        flash("No questions are available for this quiz.", "error")
        return redirect(url_for('quizzes'))

    # Get options for every question
    for question in questions:

        cursor.execute("""
            SELECT option_id, option_text
            FROM quiz_options
            WHERE question_id = %s
        """, (question['question_id'],))

        question['options'] = cursor.fetchall()

    # Set time limit based on difficulty
    time_limits = {
        'Easy': 5,
        'Medium': 10,
        'Hard': 15
    }

    time_limit = time_limits.get(quiz['difficulty'], 5)

    # Check for an existing unfinished attempt
    cursor.execute("""
        SELECT attempt_id
        FROM attempts
        WHERE user_id = %s
        AND quiz_id = %s
        AND completed_at IS NULL
        ORDER BY attempt_id DESC
        LIMIT 1
    """, (session['user_id'], quiz_id))

    existing_attempt = cursor.fetchone()

    if existing_attempt:
        attempt_id = existing_attempt['attempt_id']

    else:
        # Create a new quiz attempt
        cursor.execute("""
            INSERT INTO attempts
            (user_id, quiz_id, total_questions, started_at)
            VALUES (%s, %s, %s, NOW())
        """, (
            session['user_id'],
            quiz_id,
            len(questions)
        ))

        attempt_id = cursor.lastrowid

    connection.commit()

    # Calculate remaining time
    cursor.execute("""
        SELECT GREATEST(
            0,
            (%s * 60) - TIMESTAMPDIFF(SECOND, started_at, NOW())
        ) AS remaining_seconds
        FROM attempts
        WHERE attempt_id = %s
    """, (time_limit, attempt_id))

    remaining_seconds = cursor.fetchone()['remaining_seconds']

    cursor.close()
    connection.close()

    return render_template(
        'start_quiz.html',
        quiz=quiz,
        questions=questions,
        attempt_id=attempt_id,
        remaining_seconds=remaining_seconds,
        time_limit=time_limit
    )


# SUBMIT QUIZ
@app.route('/submit_quiz/<int:attempt_id>', methods=['POST'])
def submit_quiz(attempt_id):

    if not session.get('user_id'):
        return redirect(url_for('login'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    # Get quiz attempt
    cursor.execute("""
        SELECT * FROM attempts
        WHERE attempt_id = %s AND user_id = %s
    """, (attempt_id, session['user_id']))

    attempt = cursor.fetchone()

    if not attempt:
        cursor.close()
        connection.close()
        return redirect(url_for('quizzes'))

    # Prevent duplicate submission
    if attempt['completed_at'] is not None:
        cursor.close()
        connection.close()
        return redirect(url_for('quizzes'))

    # Get quiz details
    cursor.execute("""
        SELECT * FROM quizzes
        WHERE quiz_id = %s
    """, (attempt['quiz_id'],))

    quiz = cursor.fetchone()

    # Set time limit based on difficulty
    time_limits = {
        'Easy': 5,
        'Medium': 10,
        'Hard': 15
    }

    time_limit = time_limits.get(quiz['difficulty'], 5)

    # Check elapsed time
    cursor.execute("""
        SELECT TIMESTAMPDIFF(SECOND, started_at, NOW()) AS elapsed_seconds
        FROM attempts
        WHERE attempt_id = %s
    """, (attempt_id,))

    elapsed_seconds = cursor.fetchone()['elapsed_seconds']

    # Check whether time has expired
    time_expired = elapsed_seconds > (time_limit * 60)

    # Get all questions
    cursor.execute("""
        SELECT question_id FROM questions
        WHERE quiz_id = %s
    """, (attempt['quiz_id'],))

    questions = cursor.fetchall()

    score = 0

    # Check answers only if time has not expired
    if not time_expired:

        for question in questions:

            question_id = question['question_id']

            selected_option = request.form.get(
                f'question_{question_id}'
            )

            is_correct = 0

            if selected_option:

                cursor.execute("""
                    SELECT is_correct FROM quiz_options
                    WHERE option_id = %s AND question_id = %s
                """, (selected_option, question_id))

                answer = cursor.fetchone()

                if answer and answer['is_correct']:
                    score += 1
                    is_correct = 1

                # Save answer
                cursor.execute("""
                    INSERT INTO attempt_answers
                    (attempt_id, question_id, selected_option_id, is_correct)
                    VALUES (%s, %s, %s, %s)
                """, (
                    attempt_id,
                    question_id,
                    selected_option,
                    is_correct
                ))

    # Calculate result
    total_questions = len(questions)
    incorrect_answers = total_questions - score

    percentage = 0

    if total_questions > 0:
        percentage = round((score / total_questions) * 100)

    # Update attempt
    cursor.execute("""
        UPDATE attempts
        SET score = %s,
            completed_at = NOW()
        WHERE attempt_id = %s
    """, (score, attempt_id))

    connection.commit()

    cursor.close()
    connection.close()

    # Display result page
    return render_template(
        'result.html',
        quiz=quiz,
        score=score,
        total_questions=total_questions,
        correct_answers=score,
        incorrect_answers=incorrect_answers,
        percentage=percentage,
        attempt_id=attempt_id
    )

    # Get quiz attempt
    cursor.execute("""
        SELECT * FROM attempts
        WHERE attempt_id = %s AND user_id = %s
    """, (attempt_id, session['user_id']))

    attempt = cursor.fetchone()

    if not attempt:
        cursor.close()
        connection.close()
        return redirect(url_for('quizzes'))

    # Prevent submitting the same attempt again
    if attempt['completed_at'] is not None:
        cursor.close()
        connection.close()
        return redirect(url_for('quizzes'))

    score = 0

    # Get all questions
    cursor.execute("""
        SELECT question_id FROM questions
        WHERE quiz_id = %s
    """, (attempt['quiz_id'],))

    questions = cursor.fetchall()

    # Check and save answers
    for question in questions:

        question_id = question['question_id']

        selected_option = request.form.get(
            f'question_{question_id}'
        )

        if selected_option:

            cursor.execute("""
                SELECT is_correct FROM quiz_options
                WHERE option_id = %s AND question_id = %s
            """, (selected_option, question_id))

            answer = cursor.fetchone()

            is_correct = 0

            if answer and answer['is_correct']:
                score += 1
                is_correct = 1

            # Save selected answer
            cursor.execute("""
                INSERT INTO attempt_answers
                (attempt_id, question_id, selected_option_id, is_correct)
                VALUES (%s, %s, %s, %s)
            """, (
                attempt_id,
                question_id,
                selected_option,
                is_correct
            ))

    # Update attempt score
    cursor.execute("""
        UPDATE attempts
        SET score = %s,
            completed_at = NOW()
        WHERE attempt_id = %s
    """, (score, attempt_id))

    connection.commit()

    cursor.close()
    connection.close()

    return f"Quiz submitted successfully! Your score is {score}/{len(questions)}"


# REGISTRATION
@app.route('/register', methods=['GET', 'POST'])
def register():

    if request.method == 'POST':

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if len(name) < 2 or len(name) > 100:
            flash("Name must be between 2 and 100 characters.", "error")

        elif not all(ch.isalpha() or ch in " .'-" for ch in name) or not any(ch.isalpha() for ch in name):
            flash("Please enter a valid name.", "error")

        elif not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            flash("Please enter a valid email address.", "error")

        elif len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")

        elif not re.search(r"[A-Z]", password):
            flash("Password must contain an uppercase letter.", "error")

        elif not re.search(r"[a-z]", password):
            flash("Password must contain a lowercase letter.", "error")

        elif not re.search(r"[0-9]", password):
            flash("Password must contain a number.", "error")

        elif not any(not ch.isalnum() and not ch.isspace() for ch in password):
            flash("Password must contain a special character.", "error")

        elif password != confirm_password:
            flash("Passwords do not match.", "error")

        else:

            connection = None
            cursor = None

            try:
                connection = get_db_connection()
                cursor = connection.cursor()

                cursor.execute(
                    "SELECT user_id FROM users WHERE email = %s",
                    (email,)
                )

                if cursor.fetchone():
                    flash("This email is already registered.", "error")

                else:

                    password_hash = generate_password_hash(password)

                    cursor.execute(
                        """INSERT INTO users
                        (name, email, password_hash)
                        VALUES (%s, %s, %s)""",
                        (name, email, password_hash)
                    )

                    connection.commit()

                    flash("Account created successfully! Please log in.", "success")
                    return redirect(url_for('login'))

            except mysql.connector.Error:

                if connection:
                    connection.rollback()

                flash("Something went wrong. Please try again.", "error")

            finally:

                if cursor:
                    cursor.close()

                if connection and connection.is_connected():
                    connection.close()

    return render_template('register.html')


# LOGIN
@app.route('/login', methods=['GET', 'POST'])
def login():

    if request.method == 'POST':

        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        if not email or not password:
            flash("Please enter your email and password.", "error")

        else:

            connection = None
            cursor = None

            try:
                connection = get_db_connection()
                cursor = connection.cursor(dictionary=True)

                cursor.execute(
                    "SELECT * FROM users WHERE email = %s",
                    (email,)
                )

                user = cursor.fetchone()

                if user and check_password_hash(user['password_hash'], password):

                    session.clear()
                    session['user_id'] = user['user_id']
                    session['user_name'] = user['name']
                    session['user_role'] = user['role']

                    flash("Login successful! Welcome to QuizMaster.", "success")

                    return redirect(url_for('home'))

                else:
                    flash("Invalid email or password.", "error")

            except mysql.connector.Error:

                flash("Unable to log in right now. Please try again.", "error")

            finally:

                if cursor:
                    cursor.close()

                if connection and connection.is_connected():
                    connection.close()

    return render_template('login.html')


# ADMIN LOGIN
@app.route('/admin-login', methods=['GET', 'POST'])
def admin_login():

    if request.method == 'POST':

        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')

        connection = None
        cursor = None

        try:
            connection = get_db_connection()
            cursor = connection.cursor(dictionary=True)

            cursor.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,)
            )

            user = cursor.fetchone()

            if user and check_password_hash(user['password_hash'], password):

                if user['role'] == 'admin':

                    session.clear()
                    session['user_id'] = user['user_id']
                    session['user_name'] = user['name']
                    session['user_role'] = user['role']

                    flash("Welcome to Admin Panel!", "success")
                    return redirect(url_for('admin_dashboard'))

                else:
                    flash("Access denied! Admin account required.", "error")

            else:
                flash("Invalid email or password.", "error")

        except mysql.connector.Error:
            flash("Unable to log in right now. Please try again.", "error")

        finally:
            if cursor:
                cursor.close()

            if connection and connection.is_connected():
                connection.close()

    return render_template('admin_login.html')

# LOGOUT
@app.route('/logout')
def logout():

    session.clear()

    flash("You have been logged out successfully.", "success")

    return redirect(url_for('login'))


# DATABASE TEST
@app.route('/test-db')
def test_db():

    try:
        connection = get_db_connection()
        connection.close()

        return "MySQL Connected Successfully!"

    except Exception as e:
        return f"Database Connection Failed: {e}"


# RUN APPLICATION

@app.route('/my_results')
def my_results():

    if not session.get('user_id'):
        return redirect(url_for('login'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT
            a.attempt_id,
            q.title,
            a.score,
            a.total_questions,
            a.completed_at,
            ROUND((a.score / a.total_questions) * 100) AS percentage
        FROM attempts a
        JOIN quizzes q ON a.quiz_id = q.quiz_id
        WHERE a.user_id = %s
        AND a.completed_at IS NOT NULL
        ORDER BY a.completed_at DESC
    """, (session['user_id'],))

    results = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template('my_results.html', results=results)


@app.route('/review_answers/<int:attempt_id>')
def review_answers(attempt_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT * FROM attempts
        WHERE attempt_id = %s AND user_id = %s
    """, (attempt_id, session['user_id']))

    attempt = cursor.fetchone()

    if not attempt or not attempt['completed_at']:
        cursor.close()
        conn.close()
        flash("Result not found.", "error")
        return redirect(url_for('my_results'))

    cursor.execute("""
        SELECT q.question_text, q.explanation,
               aa.is_correct,
               selected.option_text AS selected_answer,
               correct.option_text AS correct_answer
        FROM attempt_answers aa
        JOIN questions q
            ON aa.question_id = q.question_id
        LEFT JOIN quiz_options selected
            ON aa.selected_option_id = selected.option_id
        LEFT JOIN quiz_options correct
            ON correct.question_id = q.question_id
            AND correct.is_correct = 1
        WHERE aa.attempt_id = %s
        ORDER BY q.question_id
    """, (attempt_id,))

    answers = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('answer_review.html', answers=answers)




# PROFILE PAGE
@app.route('/profile', methods=['GET', 'POST'])
def profile():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == 'POST':

        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()

        if not name or not email:
            flash('Name and email cannot be empty.')

        else:
            cursor.execute("""
                SELECT user_id FROM users
                WHERE email = %s AND user_id != %s
            """, (email, session['user_id']))

            existing_user = cursor.fetchone()

            if existing_user:
                flash('This email address is already registered.')

            else:
                cursor.execute("""
                    UPDATE users
                    SET name = %s, email = %s
                    WHERE user_id = %s
                """, (name, email, session['user_id']))

                conn.commit()
                flash('Profile updated successfully!')

    cursor.execute("""
        SELECT name, email, role
        FROM users
        WHERE user_id = %s
    """, (session['user_id'],))

    user = cursor.fetchone()

    cursor.execute("""
        SELECT c.category_name, COUNT(a.attempt_id) AS quiz_count
        FROM attempts a
        JOIN quizzes q ON a.quiz_id = q.quiz_id
        JOIN categories c ON q.category_id = c.category_id
        WHERE a.user_id = %s
        AND a.completed_at IS NOT NULL
        GROUP BY c.category_id, c.category_name
        ORDER BY quiz_count DESC, c.category_name ASC
        LIMIT 5
    """, (session['user_id'],))

    top_interests = cursor.fetchall()

    cursor.close()
    conn.close()

    if not user:
        return redirect(url_for('login'))

    return render_template(
        'profile.html',
        user=user,
        top_interests=top_interests
    )


# CHANGE PASSWORD
@app.route('/change-password', methods=['GET', 'POST'])
def change_password():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':

        current_password = request.form.get('current_password', '')
        new_password = request.form.get('new_password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not current_password or not new_password or not confirm_password:
            flash('Please fill in all fields.', 'error')

        elif new_password != confirm_password:
            flash('New passwords do not match.', 'error')

        elif len(new_password) < 8:
            flash('New password must be at least 8 characters.', 'error')

        else:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)

            cursor.execute("""
                SELECT password_hash FROM users
                WHERE user_id = %s
            """, (session['user_id'],))

            user = cursor.fetchone()

            if user and check_password_hash(user['password_hash'], current_password):

                new_hash = generate_password_hash(new_password)

                cursor.execute("""
                    UPDATE users
                    SET password_hash = %s
                    WHERE user_id = %s
                """, (new_hash, session['user_id']))

                conn.commit()
                flash('Password changed successfully!', 'success')

            else:
                flash('Current password is incorrect.', 'error')

            cursor.close()
            conn.close()

    return render_template('change_password.html')


@app.route('/analytics')
def analytics():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT
            COUNT(*) AS total_quizzes,
            COALESCE(AVG((score / NULLIF(total_questions, 0)) * 100), 0) AS average_score,
            COALESCE(MAX((score / NULLIF(total_questions, 0)) * 100), 0) AS best_score
        FROM attempts
        WHERE user_id = %s AND completed_at IS NOT NULL
    """, (session['user_id'],))

    stats = cursor.fetchone()

    cursor.close()
    conn.close()

    return render_template(
        'analytics.html',
        total_quizzes=stats['total_quizzes'],
        average_score=round(stats['average_score'], 1),
        best_score=round(stats['best_score'], 1)
    )
 


@app.route('/admin')
def admin_dashboard():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT COUNT(*) AS total FROM categories")
    total_categories = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM quizzes")
    total_quizzes = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM questions")
    total_questions = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM users")
    total_users = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM users WHERE role = 'student'")
    total_students = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM users WHERE role = 'admin'")
    total_admins = cursor.fetchone()['total']

    cursor.execute("SELECT COUNT(*) AS total FROM attempts")
    total_attempts = cursor.fetchone()['total']

    cursor.execute("""
        SELECT q.title, COUNT(a.attempt_id) AS attempts
        FROM quizzes q
        LEFT JOIN attempts a ON q.quiz_id = a.quiz_id
        GROUP BY q.quiz_id, q.title
        ORDER BY attempts DESC
        LIMIT 1
    """)
    popular_quiz = cursor.fetchone()

    cursor.execute("""
        SELECT c.category_name, COUNT(a.attempt_id) AS attempts
        FROM categories c
        JOIN quizzes q ON c.category_id = q.category_id
        JOIN attempts a ON q.quiz_id = a.quiz_id
        GROUP BY c.category_id, c.category_name
        ORDER BY attempts DESC
        LIMIT 1
    """)
    popular_category = cursor.fetchone()

    cursor.execute("""
        SELECT
            u.name AS student_name,
            q.title AS quiz_title,
            a.score,
            a.total_questions,
            a.completed_at
        FROM attempts a
        JOIN users u ON a.user_id = u.user_id
        JOIN quizzes q ON a.quiz_id = q.quiz_id
        ORDER BY a.started_at DESC
        LIMIT 5
    """)
    recent_attempts = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        'admin_dashboard.html',
        total_categories=total_categories,
        total_quizzes=total_quizzes,
        total_questions=total_questions,
        total_users=total_users,
        total_students=total_students,
        total_admins=total_admins,
        total_attempts=total_attempts,
        popular_quiz=popular_quiz,
        popular_category=popular_category,
        recent_attempts=recent_attempts
    )


# MANAGE CATEGORIES
@app.route('/admin/categories', methods=['GET', 'POST'])
def manage_categories():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == 'POST':

        category_name = request.form.get('category_name', '').strip()

        if category_name:

            cursor.execute(
                "INSERT INTO categories (category_name) VALUES (%s)",
                (category_name,)
            )

            conn.commit()
            flash('Category added successfully!', 'success')

        else:
            flash('Please enter a category name.', 'error')

    cursor.execute("SELECT * FROM categories ORDER BY category_id")
    categories = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        'manage_categories.html',
        categories=categories
    )



# EDIT CATEGORY
@app.route('/admin/categories/edit/<int:category_id>', methods=['GET', 'POST'])
def edit_category(category_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == 'POST':

        category_name = request.form.get('category_name', '').strip()

        if category_name:
            cursor.execute(
                "UPDATE categories SET category_name = %s WHERE category_id = %s",
                (category_name, category_id)
            )

            conn.commit()
            cursor.close()
            conn.close()

            flash('Category updated successfully!', 'success')
            return redirect(url_for('manage_categories'))

    cursor.execute(
        "SELECT * FROM categories WHERE category_id = %s",
        (category_id,)
    )

    category = cursor.fetchone()

    cursor.close()
    conn.close()

    if not category:
        flash('Category not found.', 'error')
        return redirect(url_for('manage_categories'))

    return render_template('edit_category.html', category=category)

# DELETE CATEGORY
@app.route('/admin/categories/delete/<int:category_id>', methods=['POST'])
def delete_category(category_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute(
        "SELECT COUNT(*) AS total FROM quizzes WHERE category_id = %s",
        (category_id,)
    )

    result = cursor.fetchone()

    if result['total'] > 0:
        flash('Cannot delete! This category contains quizzes.', 'error')

    else:
        cursor.execute(
            "DELETE FROM categories WHERE category_id = %s",
            (category_id,)
        )

        conn.commit()
        flash('Category deleted successfully!', 'success')

    cursor.close()
    conn.close()

    return redirect(url_for('manage_categories'))

# MANAGE QUIZZES
@app.route('/admin/quizzes')
def manage_quizzes():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT quiz_id, title, category_id, difficulty
        FROM quizzes
        ORDER BY quiz_id
    """)

    quizzes = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        'manage_quizzes.html',
        quizzes=quizzes
    )
# ADD QUIZ
@app.route('/admin/quizzes/add', methods=['GET', 'POST'])
def add_quiz():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == 'POST':

        title = request.form.get('title', '').strip()
        category_id = request.form.get('category_id')
        description = request.form.get('description', '').strip()
        difficulty = request.form.get('difficulty')
        duration = request.form.get('duration')

        cursor.execute("""
            INSERT INTO quizzes
            (category_id, title, description, difficulty, duration, is_active)
            VALUES (%s, %s, %s, %s, %s, 1)
        """, (category_id, title, description, difficulty, duration))

        conn.commit()

        cursor.close()
        conn.close()

        flash('Quiz added successfully!', 'success')
        return redirect(url_for('manage_quizzes'))

    cursor.execute("SELECT * FROM categories ORDER BY category_id")
    categories = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template('add_quiz.html', categories=categories)

# EDIT QUIZ
@app.route('/admin/quizzes/edit/<int:quiz_id>', methods=['GET', 'POST'])
def edit_quiz(quiz_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash('Access denied! Admin only.')
        return redirect(url_for('home'))

    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)

    if request.method == 'POST':

        title = request.form.get('title', '').strip()
        category_id = request.form.get('category_id')
        description = request.form.get('description', '').strip()
        difficulty = request.form.get('difficulty')
        duration = request.form.get('duration')

        cursor.execute("""
            UPDATE quizzes
            SET title = %s,
                category_id = %s,
                description = %s,
                difficulty = %s,
                duration = %s
            WHERE quiz_id = %s
        """, (title, category_id, description, difficulty, duration, quiz_id))

        conn.commit()

        cursor.close()
        conn.close()

        flash('Quiz updated successfully!', 'success')
        return redirect(url_for('manage_quizzes'))

    cursor.execute(
        "SELECT * FROM quizzes WHERE quiz_id = %s",
        (quiz_id,)
    )
    quiz = cursor.fetchone()

    if not quiz:
        cursor.close()
        conn.close()
        flash('Quiz not found!', 'error')
        return redirect(url_for('manage_quizzes'))

    cursor.execute("SELECT * FROM categories ORDER BY category_id")
    categories = cursor.fetchall()

    cursor.close()
    conn.close()

    return render_template(
        'edit_quiz.html',
        quiz=quiz,
        categories=categories
    )

# DELETE QUIZ
@app.route('/admin/quizzes/delete/<int:quiz_id>', methods=['POST'])
def delete_quiz(quiz_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor()

        # Check whether students have attempted this quiz
        cursor.execute(
            "SELECT COUNT(*) FROM attempts WHERE quiz_id = %s",
            (quiz_id,)
        )

        attempts_count = cursor.fetchone()[0]

        if attempts_count > 0:
            flash("Cannot delete this quiz because students have attempted it.", "error")
            return redirect(url_for('manage_quizzes'))

        # Delete options belonging to the quiz questions
        cursor.execute("""
            DELETE FROM quiz_options
            WHERE question_id IN (
                SELECT question_id FROM questions WHERE quiz_id = %s
            )
        """, (quiz_id,))

        # Delete quiz questions
        cursor.execute(
            "DELETE FROM questions WHERE quiz_id = %s",
            (quiz_id,)
        )

        # Delete the quiz
        cursor.execute(
            "DELETE FROM quizzes WHERE quiz_id = %s",
            (quiz_id,)
        )

        connection.commit()
        flash("Quiz deleted successfully!", "success")

    except Exception as e:
        if connection:
            connection.rollback()
        flash("Error deleting quiz: " + str(e), "error")

    finally:
        if cursor:
            cursor.close()
        if connection:
            connection.close()

    return redirect(url_for('manage_quizzes'))

# MANAGE QUESTIONS
@app.route('/admin/questions')
def manage_questions():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT
            questions.question_id,
            questions.question_text,
            quizzes.title AS quiz_title
        FROM questions
        JOIN quizzes ON questions.quiz_id = quizzes.quiz_id
        ORDER BY questions.question_id
    """)

    questions = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        'manage_questions.html',
        questions=questions
    )


# ADD QUESTION
@app.route('/admin/questions/add', methods=['GET', 'POST'])
def add_question():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("SELECT quiz_id, title FROM quizzes ORDER BY title")
    quizzes = cursor.fetchall()

    if request.method == 'POST':

        quiz_id = request.form.get('quiz_id')
        question_text = request.form.get('question_text', '').strip()
        explanation = request.form.get('explanation', '').strip()

        options = [
            request.form.get('option1', '').strip(),
            request.form.get('option2', '').strip(),
            request.form.get('option3', '').strip(),
            request.form.get('option4', '').strip()
        ]

        correct_option = request.form.get('correct_option')

        if not question_text or not all(options) or correct_option not in ['1', '2', '3', '4']:
            flash("Please fill all fields and select the correct answer.", "error")

        else:
            cursor.execute("""
                INSERT INTO questions (quiz_id, question_text, explanation)
                VALUES (%s, %s, %s)
            """, (quiz_id, question_text, explanation))

            question_id = cursor.lastrowid

            for index, option in enumerate(options, start=1):
                cursor.execute("""
                    INSERT INTO quiz_options (question_id, option_text, is_correct)
                    VALUES (%s, %s, %s)
                """, (question_id, option, 1 if str(index) == correct_option else 0))

            connection.commit()

            cursor.close()
            connection.close()

            flash("Question added successfully!", "success")
            return redirect(url_for('manage_questions'))

    cursor.close()
    connection.close()

    return render_template('add_question.html', quizzes=quizzes)



# EDIT QUESTION
@app.route('/admin/questions/edit/<int:question_id>', methods=['GET', 'POST'])
def edit_question(question_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    if request.method == 'POST':

        quiz_id = request.form.get('quiz_id')
        question_text = request.form.get('question_text', '').strip()
        explanation = request.form.get('explanation', '').strip()

        options = [
            request.form.get('option1', '').strip(),
            request.form.get('option2', '').strip(),
            request.form.get('option3', '').strip(),
            request.form.get('option4', '').strip()
        ]

        correct_option = request.form.get('correct_option')

        if not question_text or not all(options) or correct_option not in ['1', '2', '3', '4']:
            flash("Please fill all fields and select the correct answer.", "error")

        else:
            cursor.execute("""
                UPDATE questions
                SET quiz_id = %s, question_text = %s, explanation = %s
                WHERE question_id = %s
            """, (quiz_id, question_text, explanation, question_id))

            cursor.execute("""
                SELECT option_id FROM quiz_options
                WHERE question_id = %s
                ORDER BY option_id
            """, (question_id,))

            option_rows = cursor.fetchall()

            for index, option in enumerate(option_rows):
                cursor.execute("""
                    UPDATE quiz_options
                    SET option_text = %s, is_correct = %s
                    WHERE option_id = %s
                """, (
                    options[index],
                    1 if str(index + 1) == correct_option else 0,
                    option['option_id']
                ))

            connection.commit()

            cursor.close()
            connection.close()

            flash("Question updated successfully!", "success")
            return redirect(url_for('manage_questions'))

    cursor.execute("SELECT * FROM questions WHERE question_id = %s", (question_id,))
    question = cursor.fetchone()

    cursor.execute("SELECT quiz_id, title FROM quizzes ORDER BY title")
    quizzes = cursor.fetchall()

    cursor.execute("""
        SELECT * FROM quiz_options
        WHERE question_id = %s
        ORDER BY option_id
    """, (question_id,))

    options = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        'edit_question.html',
        question=question,
        quizzes=quizzes,
        options=options
    )

# DELETE QUESTION
@app.route('/admin/questions/delete/<int:question_id>', methods=['POST'])
def delete_question(question_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT COUNT(*) AS total
        FROM attempt_answers
        WHERE question_id = %s
    """, (question_id,))

    result = cursor.fetchone()

    if result['total'] > 0:
        flash("Cannot delete this question because it is used in quiz attempts.", "error")

    else:
        cursor.execute(
            "DELETE FROM quiz_options WHERE question_id = %s",
            (question_id,)
        )

        cursor.execute(
            "DELETE FROM questions WHERE question_id = %s",
            (question_id,)
        )

        connection.commit()
        flash("Question deleted successfully!", "success")

    cursor.close()
    connection.close()

    return redirect(url_for('manage_questions'))



# MANAGE USERS
@app.route('/admin/users')
def manage_users():

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT user_id, name, email, role, created_at
        FROM users
        ORDER BY user_id DESC
    """)

    users = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template('manage_users.html', users=users)



# CHANGE USER ROLE
@app.route('/admin/users/change-role/<int:user_id>', methods=['POST'])
def change_user_role(user_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    new_role = request.form.get('role')

    if new_role not in ['student', 'admin']:
        flash("Invalid role selected.", "error")
        return redirect(url_for('manage_users'))

    if user_id == session.get('user_id'):
        flash("You cannot change your own role.", "error")
        return redirect(url_for('manage_users'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute(
        "SELECT role FROM users WHERE user_id = %s",
        (user_id,)
    )
    user = cursor.fetchone()

    if not user:
        flash("User not found.", "error")

    elif user['role'] == 'admin' and new_role == 'student':

        cursor.execute("""
            SELECT COUNT(*) AS total
            FROM users
            WHERE role = 'admin'
        """)
        result = cursor.fetchone()

        if result['total'] <= 1:
            flash("You cannot remove the last admin.", "error")
        else:
            cursor.execute(
                "UPDATE users SET role = %s WHERE user_id = %s",
                (new_role, user_id)
            )
            connection.commit()
            flash("User role updated successfully!", "success")

    else:
        cursor.execute(
            "UPDATE users SET role = %s WHERE user_id = %s",
            (new_role, user_id)
        )
        connection.commit()
        flash("User role updated successfully!", "success")

    cursor.close()
    connection.close()

    return redirect(url_for('manage_users'))



# DELETE USER
@app.route('/admin/users/delete/<int:user_id>', methods=['POST'])
def delete_user(user_id):

    if 'user_id' not in session:
        return redirect(url_for('login'))

    if session.get('user_role') != 'admin':
        flash("Access denied! Admin only.", "error")
        return redirect(url_for('dashboard'))

    if user_id == session.get('user_id'):
        flash("You cannot delete your own account.", "error")
        return redirect(url_for('manage_users'))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute(
        "SELECT role FROM users WHERE user_id = %s",
        (user_id,)
    )
    user = cursor.fetchone()

    if not user:
        flash("User not found.", "error")

    elif user['role'] == 'admin':

        cursor.execute("""
            SELECT COUNT(*) AS total
            FROM users
            WHERE role = 'admin'
        """)
        result = cursor.fetchone()

        if result['total'] <= 1:
            flash("You cannot delete the last admin.", "error")
        else:
            cursor.execute(
                "SELECT COUNT(*) AS total FROM attempts WHERE user_id = %s",
                (user_id,)
            )
            attempts = cursor.fetchone()

            if attempts['total'] > 0:
                flash("Cannot delete this user because they have quiz attempts.", "error")
            else:
                cursor.execute(
                    "DELETE FROM user_badges WHERE user_id = %s",
                    (user_id,)
                )
                cursor.execute(
                    "DELETE FROM users WHERE user_id = %s",
                    (user_id,)
                )
                connection.commit()
                flash("User deleted successfully!", "success")

    else:
        cursor.execute(
            "SELECT COUNT(*) AS total FROM attempts WHERE user_id = %s",
            (user_id,)
        )
        attempts = cursor.fetchone()

        if attempts['total'] > 0:
            flash("Cannot delete this user because they have quiz attempts.", "error")
        else:
            cursor.execute(
                "DELETE FROM user_badges WHERE user_id = %s",
                (user_id,)
            )
            cursor.execute(
                "DELETE FROM users WHERE user_id = %s",
                (user_id,)
            )
            connection.commit()
            flash("User deleted successfully!", "success")

    cursor.close()
    connection.close()

    return redirect(url_for('manage_users'))


# ALL CATEGORIES
@app.route('/categories')
def all_categories():

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute("""
        SELECT c.category_id, c.category_name,
        COUNT(q.quiz_id) AS quiz_count
        FROM categories c
        LEFT JOIN quizzes q
        ON c.category_id = q.category_id
        AND q.is_active = TRUE
        GROUP BY c.category_id, c.category_name
        ORDER BY c.category_name
    """)

    categories = cursor.fetchall()

    cursor.close()
    connection.close()
    return render_template(
    'category.html',
    categories=categories
)

if __name__ == '__main__':
    app.run(debug=True)