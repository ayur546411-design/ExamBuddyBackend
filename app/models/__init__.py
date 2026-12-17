# Import all models here so Alembic can discover them
from .school import School
from .department import Department
from .semester import Semester
from .subject import Subject
from .document import Document
from .user import User
from .admin_user import AdminUser
from .notification import Notification
from .userfeedback import UserFeedback
from .banner import Banner
from .content_request import ContentRequest
from .exam_timetable import ExamTimetable, ExamTimetableEntry
from .elective_hub import ElectiveHubSetting, UserElectiveSubject
