from fastapi import FastAPI, APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from passlib.context import CryptContext
from jose import JWTError, jwt
from datetime import datetime, timedelta, timezone
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Dict, Any
import uuid

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Security
SECRET_KEY = os.environ.get("JWT_SECRET", "your-secret-key-change-in-production")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

# Create the main app without a prefix
app = FastAPI(title="Cybersecurity Task Management API")

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

# Pydantic Models
class UserBase(BaseModel):
    email: str  # Changed from EmailStr to str to allow .local domains
    full_name: str
    role: str = "user"  # "admin" or "user"

class UserCreate(UserBase):
    password: str

class User(UserBase):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    is_active: bool = True
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class UserResponse(BaseModel):
    id: str
    email: str
    full_name: str
    role: str
    is_active: bool
    created_at: datetime

class UserLogin(BaseModel):
    email: str
    password: str

class Token(BaseModel):
    access_token: str
    token_type: str
    user: UserResponse

class TaskBase(BaseModel):
    title: str
    description: Optional[str] = ""
    team: str  # "Red Team", "Blue Team", "Forensics", "Threat Intel"
    status: str = "open"  # "open", "in_progress", "completed"
    priority: str = "medium"  # "low", "medium", "high", "critical"
    assigned_to: Optional[str] = None
    due_date: Optional[datetime] = None
    notes: Optional[str] = ""

class TaskCreate(TaskBase):
    pass

class Task(TaskBase):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_by: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    team: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    assigned_to: Optional[str] = None
    due_date: Optional[datetime] = None
    notes: Optional[str] = None

class TeamStats(BaseModel):
    team: str
    total_tasks: int
    completed_tasks: int
    open_tasks: int
    in_progress_tasks: int
    completion_rate: float

class DashboardStats(BaseModel):
    total_tasks: int
    completed_tasks: int
    open_tasks: int
    in_progress_tasks: int
    completion_rate: float
    team_stats: List[TeamStats]

# Content Management Models
class ContentItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    key: str  # unique identifier like "site_title", "welcome_message"
    value: str
    description: Optional[str] = ""
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class ContentCreate(BaseModel):
    key: str
    value: str
    description: Optional[str] = ""

class ContentUpdate(BaseModel):
    value: str
    description: Optional[str] = None

# Utility Functions
def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=15)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

async def get_current_user(token: HTTPAuthorizationCredentials = Depends(security)):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    
    user = await db.users.find_one({"id": user_id})
    if user is None:
        raise credentials_exception
    return User(**user)

async def get_admin_user(current_user: User = Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not enough permissions"
        )
    return current_user

# Authentication Endpoints
@api_router.post("/auth/register", response_model=UserResponse)
async def register(user: UserCreate):
    # Check if user already exists
    existing_user = await db.users.find_one({"email": user.email})
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    
    # Hash password and create user
    hashed_password = get_password_hash(user.password)
    user_dict = user.dict()
    user_dict["password"] = hashed_password
    user_obj = User(**{k: v for k, v in user_dict.items() if k != "password"})
    
    # Save to database
    user_data = user_obj.dict()
    user_data["password"] = hashed_password
    await db.users.insert_one(user_data)
    
    return UserResponse(**user_obj.dict())

@api_router.post("/auth/login", response_model=Token)
async def login(user_data: UserLogin):
    user = await db.users.find_one({"email": user_data.email})
    if not user or not verify_password(user_data.password, user["password"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user["id"]}, expires_delta=access_token_expires
    )
    
    user_response = UserResponse(**user)
    return Token(
        access_token=access_token,
        token_type="bearer",
        user=user_response
    )

@api_router.get("/auth/me", response_model=UserResponse)
async def get_current_user_info(current_user: User = Depends(get_current_user)):
    return UserResponse(**current_user.dict())

# User Management (Admin only)
@api_router.get("/users", response_model=List[UserResponse])
async def get_users(current_user: User = Depends(get_admin_user)):
    users = await db.users.find().to_list(1000)
    return [UserResponse(**user) for user in users]

@api_router.post("/users", response_model=UserResponse)
async def create_user(user: UserCreate, current_user: User = Depends(get_admin_user)):
    existing_user = await db.users.find_one({"email": user.email})
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    
    hashed_password = get_password_hash(user.password)
    user_dict = user.dict()
    user_dict["password"] = hashed_password
    user_obj = User(**{k: v for k, v in user_dict.items() if k != "password"})
    
    user_data = user_obj.dict()
    user_data["password"] = hashed_password
    await db.users.insert_one(user_data)
    
    return UserResponse(**user_obj.dict())

@api_router.delete("/users/{user_id}")
async def delete_user(user_id: str, current_user: User = Depends(get_admin_user)):
    result = await db.users.delete_one({"id": user_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="User not found")
    return {"message": "User deleted successfully"}

# Task Management
@api_router.get("/tasks", response_model=List[Task])
async def get_tasks(
    team: Optional[str] = None,
    status: Optional[str] = None,
    current_user: User = Depends(get_current_user)
):
    query = {}
    if team:
        query["team"] = team
    if status:
        query["status"] = status
    
    tasks = await db.tasks.find(query).to_list(1000)
    return [Task(**task) for task in tasks]

@api_router.post("/tasks", response_model=Task)
async def create_task(task: TaskCreate, current_user: User = Depends(get_current_user)):
    task_dict = task.dict()
    task_dict["created_by"] = current_user.id
    task_obj = Task(**task_dict)
    
    await db.tasks.insert_one(task_obj.dict())
    return task_obj

@api_router.get("/tasks/{task_id}", response_model=Task)
async def get_task(task_id: str, current_user: User = Depends(get_current_user)):
    task = await db.tasks.find_one({"id": task_id})
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return Task(**task)

@api_router.put("/tasks/{task_id}", response_model=Task)
async def update_task(
    task_id: str,
    task_update: TaskUpdate,
    current_user: User = Depends(get_current_user)
):
    task = await db.tasks.find_one({"id": task_id})
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    
    update_data = {k: v for k, v in task_update.dict().items() if v is not None}
    update_data["updated_at"] = datetime.now(timezone.utc)
    
    await db.tasks.update_one({"id": task_id}, {"$set": update_data})
    
    updated_task = await db.tasks.find_one({"id": task_id})
    return Task(**updated_task)

@api_router.delete("/tasks/{task_id}")
async def delete_task(task_id: str, current_user: User = Depends(get_current_user)):
    result = await db.tasks.delete_one({"id": task_id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Task not found")
    return {"message": "Task deleted successfully"}

# Dashboard and Statistics
@api_router.get("/dashboard/stats", response_model=DashboardStats)
async def get_dashboard_stats(current_user: User = Depends(get_current_user)):
    tasks = await db.tasks.find().to_list(1000)
    
    total_tasks = len(tasks)
    completed_tasks = len([t for t in tasks if t["status"] == "completed"])
    open_tasks = len([t for t in tasks if t["status"] == "open"])
    in_progress_tasks = len([t for t in tasks if t["status"] == "in_progress"])
    completion_rate = (completed_tasks / total_tasks * 100) if total_tasks > 0 else 0
    
    teams = ["Red Team", "Blue Team", "Forensics", "Threat Intel"]
    team_stats = []
    
    for team in teams:
        team_tasks = [t for t in tasks if t["team"] == team]
        team_total = len(team_tasks)
        team_completed = len([t for t in team_tasks if t["status"] == "completed"])
        team_open = len([t for t in team_tasks if t["status"] == "open"])
        team_in_progress = len([t for t in team_tasks if t["status"] == "in_progress"])
        team_completion_rate = (team_completed / team_total * 100) if team_total > 0 else 0
        
        team_stats.append(TeamStats(
            team=team,
            total_tasks=team_total,
            completed_tasks=team_completed,
            open_tasks=team_open,
            in_progress_tasks=team_in_progress,
            completion_rate=team_completion_rate
        ))
    
    return DashboardStats(
        total_tasks=total_tasks,
        completed_tasks=completed_tasks,
        open_tasks=open_tasks,
        in_progress_tasks=in_progress_tasks,
        completion_rate=completion_rate,
        team_stats=team_stats
    )

# Content Management (Admin only)
@api_router.get("/content", response_model=List[ContentItem])
async def get_content(current_user: User = Depends(get_admin_user)):
    content_items = await db.content.find().to_list(1000)
    return [ContentItem(**item) for item in content_items]

@api_router.post("/content", response_model=ContentItem)
async def create_content(content: ContentCreate, current_user: User = Depends(get_admin_user)):
    existing = await db.content.find_one({"key": content.key})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Content key already exists"
        )
    
    content_obj = ContentItem(**content.dict())
    await db.content.insert_one(content_obj.dict())
    return content_obj

@api_router.put("/content/{content_key}", response_model=ContentItem)
async def update_content(
    content_key: str,
    content_update: ContentUpdate,
    current_user: User = Depends(get_admin_user)
):
    existing = await db.content.find_one({"key": content_key})
    if not existing:
        raise HTTPException(status_code=404, detail="Content not found")
    
    update_data = {k: v for k, v in content_update.dict().items() if v is not None}
    update_data["updated_at"] = datetime.now(timezone.utc)
    
    await db.content.update_one({"key": content_key}, {"$set": update_data})
    
    updated_content = await db.content.find_one({"key": content_key})
    return ContentItem(**updated_content)

@api_router.get("/content/{content_key}", response_model=ContentItem)
async def get_content_item(content_key: str):
    content = await db.content.find_one({"key": content_key})
    if not content:
        raise HTTPException(status_code=404, detail="Content not found")
    return ContentItem(**content)

# Initialize default content and admin user
@app.on_event("startup")
async def startup_event():
    # Create default admin user if not exists
    admin_user = await db.users.find_one({"email": "admin@cybersec.local"})
    if not admin_user:
        hashed_password = get_password_hash("admin123")
        admin_data = {
            "id": str(uuid.uuid4()),
            "email": "admin@cybersec.local",
            "full_name": "System Administrator",
            "role": "admin",
            "is_active": True,
            "password": hashed_password,
            "created_at": datetime.now(timezone.utc)
        }
        await db.users.insert_one(admin_data)
        print("Default admin user created: admin@cybersec.local / admin123")
    
    # Initialize default content
    default_content = [
        {"key": "site_title", "value": "Cybersecurity Task Management", "description": "Main site title"},
        {"key": "dashboard_subtitle", "value": "4 teams tracking cybersecurity operations", "description": "Dashboard subtitle"},
        {"key": "welcome_message", "value": "Welcome to your cybersecurity command center", "description": "Welcome message"}
    ]
    
    for content in default_content:
        existing = await db.content.find_one({"key": content["key"]})
        if not existing:
            content_obj = ContentItem(**content)
            await db.content.insert_one(content_obj.dict())

# Include the router in the main app
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()