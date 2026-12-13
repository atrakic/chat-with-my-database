-- Employees and salaries by department
SELECT d.name, COUNT(e.id) AS employees,
       ROUND(AVG(e.salary), 2) AS average_salary
FROM departments d
LEFT JOIN employees e ON e.department_id = d.id
GROUP BY d.id, d.name;

-- Project staffing
SELECT p.name, COUNT(ep.employee_id) AS employees
FROM projects p
LEFT JOIN employee_projects ep ON ep.project_id = p.id
GROUP BY p.id, p.name;

-- Employee project assignments
SELECT e.name AS employee, p.name AS project
FROM employees e
JOIN employee_projects ep ON ep.employee_id = e.id
JOIN projects p ON p.id = ep.project_id
ORDER BY e.name, p.name;

-- Unassigned employees
SELECT e.name, e.title
FROM employees e
WHERE NOT EXISTS (
    SELECT 1 FROM employee_projects ep WHERE ep.employee_id = e.id
);
